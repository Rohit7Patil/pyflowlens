<?php
// Runs inside the traced PHP program: reports calls, lines and variables.
// Looking at a value never runs the program's code (no getters or __toString).

require_once __DIR__ . '/stream.php';
require_once __DIR__ . '/instrument.php';

final class PyflowlensRecorder
{
    private const LINKS = ['next' => true, 'prev' => true, 'left' => true, 'right' => true, 'children' => true];
    private const SKIP = ['GLOBALS' => true, '_SERVER' => true, '_COOKIE' => true, '_FILES' => true,
        '_ENV' => true, '_REQUEST' => true, '_SESSION' => true, 'argv' => true, 'argc' => true];

    private static $out = null;
    private static string $root = '';
    private static array $stack = [];       // ids of the frames running, innermost last
    private static array $open = [];        // id => what to report when it returns
    private static int $max = 4000;
    private static int $steps = 0;
    public static bool $full = false;       // no more steps: stop gathering variables
    private static int $ids = 0;
    private static ?string $tr = null;
    private static ?array $request = null;  // not yet reported
    private static bool $announced = false;
    private static array $classes = [];
    private static array $escapes = [];

    public static function start(): bool
    {
        if (self::$out !== null) {
            return true;
        }
        $folder = getenv('PYFLOWLENS_EVENTS');
        if ($folder === false || PHP_VERSION_ID < 80000 || !function_exists('token_get_all')) {
            return false;
        }
        $out = @fopen($folder . '/php-' . getmypid() . '.ndjson', 'a');
        if (!$out) {
            return false;
        }
        self::$out = $out;
        $root = getenv('PYFLOWLENS_ROOT') ?: getcwd();
        self::$root = rtrim(self::slashes(realpath($root) ?: $root), '/');
        self::$max = (int) (getenv('PYFLOWLENS_MAX_STEPS') ?: 4000);
        if (PHP_SAPI === 'cli-server') {
            self::$tr = getmypid() . '-' . bin2hex(random_bytes(4));
            self::$request = [
                'method' => $_SERVER['REQUEST_METHOD'] ?? 'GET',
                'path' => strtok((string) ($_SERVER['REQUEST_URI'] ?? '/'), '?'),
                'query' => (string) ($_SERVER['QUERY_STRING'] ?? ''),
                'origin' => (string) strtok((string) ($_SERVER['HTTP_REFERER'] ?? $_SERVER['HTTP_ORIGIN'] ?? ''), '?'),
            ];
        }
        // Registered from inside a shutdown function, so it runs after the program's own.
        register_shutdown_function([self::class, 'arm']);
        PyflowlensStream::on();
        return true;
    }

    public static function complain(string $what): void
    {
        static $said = false;
        if (!$said) {
            $said = true;
            file_put_contents('php://stderr', "pyflowlens: $what\n");
        }
    }

    public static function arm(): void
    {
        register_shutdown_function([self::class, 'finish']);
    }

    // Nothing that goes wrong while looking may reach the program: not an
    // exception, and not a warning for its own error handler to see.
    /** Raise a file operation's warning as PHP would have, on the program's own line. */
    public static function warn(string $message): void
    {
        [$file, $line] = ['Unknown', 0];
        foreach (debug_backtrace(DEBUG_BACKTRACE_IGNORE_ARGS) as $frame) {
            if (isset($frame['file']) && dirname($frame['file']) !== __DIR__) {
                [$file, $line] = [$frame['file'], $frame['line']];
                break;
            }
        }
        $handler = set_error_handler(null);     // only to see which one the program has
        restore_error_handler();
        if ($handler !== null && $handler(E_WARNING, $message, $file, $line) !== false) {
            return;
        }
        if (!(error_reporting() & E_WARNING)) {
            if ($handler === null) {
                @trigger_error($message, E_USER_WARNING);   // so error_get_last() still has it
            }
            return;
        }
        if (ini_get('log_errors')) {
            error_log("PHP Warning:  $message in $file on line $line");
        }
        $show = strtolower((string) ini_get('display_errors'));
        if (!in_array($show, ['1', 'on', 'yes', 'true', 'stdout', 'stderr'], true)) {
            return;
        }
        $text = PHP_SAPI !== 'cli' && ini_get('html_errors')
            ? "<br />\n<b>Warning</b>:  $message in <b>$file</b> on line <b>$line</b><br />\n"
            : "\nWarning: $message in $file on line $line\n";
        if ($show === 'stderr' && PHP_SAPI === 'cli') {
            fwrite(STDERR, $text);
        } else {
            echo $text;
        }
    }

    public static function hush(): void
    {
        set_error_handler([self::class, 'ignore']);
    }

    public static function ignore(): bool
    {
        return true;
    }

    // ---- which files belong to the project ----------------------------------

    private static function slashes(string $path): string
    {
        return str_replace('\\', '/', $path);
    }

    private static function inside(string $path, string $folder): ?string
    {
        $path = self::slashes($path);
        $prefix = $folder . '/';
        $same = PHP_OS_FAMILY === 'Windows'
            ? strncasecmp($path, $prefix, strlen($prefix)) === 0
            : str_starts_with($path, $prefix);
        return $same ? substr($path, strlen($prefix)) : null;
    }

    public static function records(string $path): bool
    {
        $inside = self::inside($path, self::$root);
        if ($inside === null || self::inside($path, self::slashes(dirname(__DIR__, 2))) !== null) {
            return false;
        }
        $folders = explode('/', $inside);
        array_pop($folders);
        foreach ($folders as $folder) {
            if ($folder === 'vendor' || $folder === 'node_modules' || str_starts_with($folder, '.')) {
                return false;
            }
        }
        // Frameworks write generated PHP here.
        $inside = "/$inside";
        return !str_contains($inside, '/storage/framework/') && !str_contains($inside, '/bootstrap/cache/')
            && !str_contains($inside, '/var/cache/');
    }

    /** The script PHP was asked to run, if it is one to record. */
    public static function takes(string $script): ?string
    {
        $real = $script === '' ? false : realpath($script);
        if ($real === false || !is_file($real) || str_ends_with($real, '.phar') || !self::records($real)) {
            return null;
        }
        $head = (string) file_get_contents($real, false, null, 0, 120);
        $php = str_ends_with($real, '.php') || str_starts_with($head, '<?php')
            || preg_match('/^#!.*php/', $head);
        return $php ? $real : null;
    }

    // ---- what the added code calls ------------------------------------------
    // Nothing here keeps an object: that would change the numbers the program's
    // own objects get.

    public static function enter(string $file, string $method, int $line, array $vars, ?object $self): ?string
    {
        self::hush();
        try {
            return self::step()
                ? self::call($file, self::name($method), $line, $line, self::read($vars, $self), false) : null;
        } catch (\Throwable $problem) {
            return self::failed($problem);
        } finally {
            restore_error_handler();
        }
    }

    /** A statement outside any function; `$id` is the frame of the file it is in. */
    public static function top(?string &$id, string $file, int $line, array $vars): void
    {
        self::hush();
        try {
            if ($id === null || !isset(self::$open[$id])) {
                if (!self::step()) {
                    return;
                }
                $id = self::call($file, '', 0, $line, self::read($vars, null), true);
            }
        } catch (\Throwable $problem) {
            self::failed($problem);
        } finally {
            restore_error_handler();
        }
        self::line($id, $line, $vars, null);
    }

    public static function line(?string $id, int $line, array $vars, ?object $self): void
    {
        if ($id === null || !isset(self::$open[$id])) {
            return;
        }
        self::hush();
        try {
            if (self::step()) {
                self::at($id, $line);
                self::send(['e' => 'line', 'id' => $id, 'line' => $line, 'vars' => self::read($vars, $self)]);
            }
        } catch (\Throwable $problem) {
            self::failed($problem);
        } finally {
            restore_error_handler();
        }
    }

    public static function ret(?string $id, int $line, array $vars, ?object $self, mixed $value): mixed
    {
        if ($id !== null && isset(self::$open[$id])) {
            self::hush();
            try {
                self::$open[$id] = ['value' => self::value($value), 'vars' => self::read($vars, $self)];
            } catch (\Throwable $problem) {
                self::failed($problem);
            } finally {
                restore_error_handler();
            }
        }
        return $value;
    }

    /** The function is about to run off its end. */
    public static function keep(?string $id, array $vars, ?object $self): void
    {
        if ($id !== null && isset(self::$open[$id])) {
            self::hush();
            try {
                self::$open[$id]['vars'] = self::read($vars, $self);
            } catch (\Throwable $problem) {
                self::failed($problem);
            } finally {
                restore_error_handler();
            }
        }
    }

    public static function leave(?string $id): void
    {
        if ($id !== null && isset(self::$open[$id])) {
            self::send(['e' => 'return', 'id' => $id] + self::$open[$id]);
            self::close($id);
        }
    }

    public static function raise(?string $id, \Throwable $error): void
    {
        if ($id === null || !isset(self::$open[$id])) {
            return;
        }
        self::hush();
        try {
            $text = self::short(get_class($error)) . ': ' . self::message($error);
            self::send(['e' => 'raise', 'id' => $id, 'exc' => $text]);
            self::close($id);
        } finally {
            restore_error_handler();
        }
    }

    public static function topRet(?string $id, int $line, array $vars, mixed $value): mixed
    {
        self::ret($id, $line, $vars, null, $value);
        self::leave($id);
        return $value;
    }

    /** The end of a file. */
    public static function end(?string $id, array $vars): void
    {
        self::keep($id, $vars, null);
        self::leave($id);
    }

    private static function failed(\Throwable $problem): mixed
    {
        self::complain("recording problem: {$problem->getMessage()}");
        return null;
    }

    private static function message(\Throwable $error): string
    {
        try {
            return self::shorten($error->getMessage(), 200);
        } catch (\Throwable $unreadable) {
            return '(message cannot be read)';
        }
    }

    /** The program's own variables, without the ones added here. */
    public static function mine(array $vars): array
    {
        return array_filter($vars, static fn($name) => !str_starts_with((string) $name, '__pf'), ARRAY_FILTER_USE_KEY);
    }

    /** Hand an error to the program's own handler, or let PHP report it. */
    public static function uncaught(\Throwable $error): void
    {
        // As PHP does: no handler is set while one runs, and if it throws, the
        // new error goes to whichever handler it put in place, if any.
        while (true) {
            $handler = set_exception_handler(null);
            if ($handler === null) {
                throw $error;
            }
            try {
                if (is_callable($handler)) {
                    $handler($error);
                } elseif (is_array($handler)) {             // a private method
                    (new \ReflectionMethod($handler[0], $handler[1]))
                        ->invoke(is_object($handler[0]) ? $handler[0] : null, $error);
                }
                restore_exception_handler();
                return;
            } catch (\Throwable $next) {
                $error = $next;
            }
        }
    }

    // ---- events ---------------------------------------------------------------

    private static function call(string $file, string $name, int $def, int $line, object $vars, bool $module): string
    {
        if (self::$request !== null) {
            self::send(['e' => 'request', 'tr' => self::$tr] + self::$request);
            self::$request = null;
            self::$announced = true;
        }
        $id = self::$tr . ':' . (++self::$ids);
        self::send(['e' => 'call', 'id' => $id, 'parent' => end(self::$stack) ?: null, 'tr' => self::$tr,
            'file' => $file, 'fn' => $name, 'def' => $def, 'line' => $line, 'vars' => $vars, 'module' => $module]);
        self::$stack[] = $id;
        self::$open[$id] = [];
        return $id;
    }

    private static function step(): bool
    {
        if (self::$steps > self::$max) {
            self::$full = true;
            return false;
        }
        self::$steps++;
        return true;
    }

    /** Note which frame is running. A generator leaves the stack without returning. */
    private static function at(string $id, int $line): void
    {
        if (end(self::$stack) === $id) {
            return;
        }
        if (!in_array($id, self::$stack, true)) {
            self::send(['e' => 'resume', 'id' => $id, 'line' => $line]);
            self::$stack[] = $id;
            return;
        }
        while (self::$stack && end(self::$stack) !== $id) {
            self::send(['e' => 'suspend', 'id' => array_pop(self::$stack), 'why' => 'yield']);
        }
    }

    private static function close(string $id): void
    {
        unset(self::$open[$id]);
        $at = array_search($id, self::$stack, true);
        if ($at !== false) {
            array_splice(self::$stack, $at, 1);
        }
    }

    private static function send(array $event): void
    {
        @fwrite(self::$out, self::json($event) . "\n");
    }

    // JSON is written by hand: json_encode() would reset what json_last_error()
    // tells the program about its own last call. Bytes that are not valid UTF-8
    // are replaced when the file is read.
    private static function quote(string $text): string
    {
        if (self::$escapes === []) {
            for ($n = 0; $n < 32; $n++) {
                self::$escapes[chr($n)] = sprintf('\\u%04x', $n);
            }
            self::$escapes += ['"' => '\\"', '\\' => '\\\\'];
        }
        return '"' . strtr($text, self::$escapes) . '"';
    }

    private static function json(mixed $value): string
    {
        if (is_string($value)) {
            return self::quote($value);
        }
        if (is_int($value)) {
            return (string) $value;
        }
        if (is_bool($value)) {
            return $value ? 'true' : 'false';
        }
        if ($value === null) {
            return 'null';
        }
        $object = is_object($value);
        $value = (array) $value;
        $next = 0;
        foreach ($value as $key => $unused) {
            if ($key !== $next++) {
                $object = true;
                break;
            }
        }
        $parts = [];
        foreach ($value as $key => $item) {
            $parts[] = ($object ? self::quote((string) $key) . ':' : '') . self::json($item);
        }
        return $object ? '{' . implode(',', $parts) . '}' : '[' . implode(',', $parts) . ']';
    }

    public static function finish(): void
    {
        $error = error_get_last();
        $fatal = $error && ($error['type'] & (E_ERROR | E_PARSE | E_CORE_ERROR | E_COMPILE_ERROR
            | E_USER_ERROR | E_RECOVERABLE_ERROR));
        if ($fatal && self::$stack) {
            $text = explode("\n", $error['message'])[0];
            $text = preg_replace(['/^Uncaught /', '/ in \S.*:\d+$/'], '', $text);
            self::send(['e' => 'error', 'id' => end(self::$stack), 'exc' => self::shorten($text, 200)]);
        }
        if (self::$announced) {
            $status = http_response_code() ?: 200;
            self::send(['e' => 'done', 'tr' => self::$tr, 'status' => $fatal && $status === 200 ? 500 : $status]);
        }
    }

    // ---- looking at values ---------------------------------------------------

    private static function name(string $method): string
    {
        if (str_contains($method, '{closure')) {
            return 'closure';
        }
        [$first, $second] = array_pad(explode('::', $method, 2), 2, null);
        return self::short($first) . ($second === null ? '' : "::$second");
    }

    public static function short(string $class): string
    {
        if (str_contains($class, '@anonymous')) {
            return 'anonymous class';
        }
        $at = strrpos($class, '\\');
        return $at === false ? $class : substr($class, $at + 1);
    }

    public static function shorten(string $text, int $length = 160): string
    {
        return strlen($text) > $length ? substr($text, 0, $length) . '…' : $text;
    }

    public static function read(array $vars, ?object $self): object
    {
        $out = [];
        if ($self !== null) {
            $out['$this'] = self::value($self, 'this');
        }
        foreach ($vars as $name => $value) {
            $name = (string) $name;
            if (isset(self::SKIP[$name]) || str_starts_with($name, '__pf')
                    || (($name === '_GET' || $name === '_POST') && !$value)) {
                continue;
            }
            $out['$' . $name] = self::value($value, $name);
        }
        return (object) $out;
    }

    public static function value(mixed $value, string $name = ''): array
    {
        $seen = [];
        $budget = 300;
        return self::snap($value, $name, 0, $seen, $budget);
    }

    private static function snap(mixed $v, string $name, int $depth, array &$seen, int &$budget): array
    {
        if ($v === null) {
            return ['k' => 'none', 'v' => 'null'];
        }
        if (is_bool($v)) {
            return ['k' => 'bool', 'v' => $v ? 'true' : 'false'];
        }
        if (is_int($v) || is_float($v)) {
            return ['k' => 'num', 'v' => var_export($v, true)];
        }
        if (is_string($v)) {
            return ['k' => 'str', 'v' => self::quote(substr($v, 0, 160)) . (strlen($v) > 160 ? '…' : '')];
        }
        if (--$budget < 0) {
            return ['k' => 'more', 'v' => '…'];
        }
        $links = isset(self::LINKS[$name]);
        $deepest = $links ? 14 : 3;
        if (is_array($v)) {
            return self::snapArray($v, $links ? $name : '', $depth, $deepest, $seen, $budget);
        }
        if (!is_object($v)) {
            return ['k' => 'opaque', 'v' => 'resource'];
        }
        if ($v instanceof \Closure) {
            return ['k' => 'func', 'v' => 'closure'];
        }
        $class = get_class($v);
        $short = self::short($class);
        if ($v instanceof \UnitEnum) {
            return ['k' => 'value', 'v' => "$short::{$v->name}"];
        }
        if ($v instanceof \Throwable) {
            return ['k' => 'error', 'v' => "$short: " . self::message($v)];
        }
        if ($v instanceof \DateTimeInterface) {
            try {
                return ['k' => 'value', 'v' => date_format($v, 'Y-m-d H:i:s T')];
            } catch (\Throwable $unset) {
                return ['k' => 'opaque', 'v' => $short];
            }
        }
        $id = spl_object_id($v);
        if (isset($seen[$id])) {
            return ['k' => 'cycle', 'v' => '↺ points back'];
        }
        // (array) reads properties directly, without calling any of the object's code.
        $items = null;
        if ($v instanceof \SplDoublyLinkedList) {
            $items = ((array) $v)["\0SplDoublyLinkedList\0dllist"] ?? null;
        } elseif ($v instanceof \ArrayObject || $v instanceof \ArrayIterator) {
            $items = (array) $v;
        } elseif ($v instanceof \Illuminate\Support\Collection) {
            $items = ((array) $v)["\0*\0items"] ?? null;
        }
        $seen[$id] = true;
        try {
            if (is_array($items)) {
                return self::snapArray($items, '', $depth, $deepest, $seen, $budget);
            }
            if ($v instanceof \stdClass) {
                return self::snapArray((array) $v, $links ? $name : '', $depth, $deepest, $seen, $budget, true);
            }
            $model = $v instanceof \Illuminate\Database\Eloquent\Model;
            if (!$model && !(self::$classes[$class] ??= self::own($v))) {
                return ['k' => 'opaque', 'v' => $short];
            }
            if ($depth >= $deepest) {
                return ['k' => 'more', 'v' => $short];
            }
            $properties = (array) $v;
            if ($model) {
                $properties = $properties["\0*\0attributes"] ?? [];
            }
            $out = [];
            foreach ($properties as $key => $item) {
                if (count($out) >= 25) {
                    break;
                }
                $at = strrpos((string) $key, "\0");     // private and protected names are prefixed
                $key = $at === false ? (string) $key : substr((string) $key, $at + 1);
                $out[] = [$key, self::snap($item, $key, $depth + 1, $seen, $budget)];
            }
            return ['k' => 'obj', 'cls' => $short, 'a' => $out];
        } finally {
            unset($seen[$id]);
        }
    }

    private static function own(object $v): bool
    {
        $file = (new \ReflectionClass($v))->getFileName();
        return $file !== false && self::records($file);
    }

    private static function snapArray(array $v, string $name, int $depth, int $deepest, array &$seen,
            int &$budget, bool $dict = false): array
    {
        $count = count($v);
        // Looking at the first keys is enough, and stays quick for a huge array.
        $list = !$dict;
        $at = 0;
        foreach ($v as $key => $unused) {
            if ($key !== $at++ || $at > 25) {
                $list = $list && $at > 25;
                break;
            }
        }
        if ($depth >= $deepest) {
            return ['k' => 'more', 'v' => ($list ? 'list of ' : 'map of ') . $count];
        }
        $out = [];
        foreach ($v as $key => $item) {
            if (count($out) >= 25) {
                break;
            }
            $out[] = $list
                ? self::snap($item, $name, $depth + 1, $seen, $budget)
                : [self::shorten((string) $key, 60), self::snap($item, (string) $key, $depth + 1, $seen, $budget)];
        }
        return $list ? ['k' => 'list', 'n' => $count, 'i' => $out] : ['k' => 'dict', 'n' => $count, 'e' => $out];
    }
}
