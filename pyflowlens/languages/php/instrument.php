<?php
// Adds reporting calls to a project's PHP source as it is loaded. The file on
// disk is never changed, and no line moves, so line numbers still match.

final class PyflowlensInstrumenter
{
    private const HEADERS = [T_IF, T_ELSEIF, T_FOR, T_FOREACH, T_WHILE, T_SWITCH, T_CATCH, T_DECLARE, T_MATCH];
    // Statements that get no report in front: they declare things, or continue the statement before.
    private const QUIET = [T_CASE, T_DEFAULT, T_ELSE, T_ELSEIF, T_CATCH, T_FINALLY, T_ENDIF, T_ENDFOR,
        T_ENDFOREACH, T_ENDWHILE, T_ENDSWITCH, T_ENDDECLARE, T_DECLARE, T_NAMESPACE, T_USE, T_FUNCTION,
        T_CLASS, T_INTERFACE, T_TRAIT, T_ABSTRACT, T_FINAL, T_CONST, T_OPEN_TAG_WITH_ECHO];
    // These leave "a statement begins here" as it was.
    private const PASSING = [T_ATTRIBUTE, T_OPEN_TAG];

    private array $tokens = [];         // [id, text, line] each
    private array $sig = [];            // positions of the tokens that matter
    private array $before = [];
    private array $after = [];
    private array $stack;
    private string $top;                // the variable holding this file's own frame
    private bool $topUsed = false;
    private bool $topAllowed = true;

    private function __construct(private string $source, string $file)
    {
        $this->top = '$__pfl_' . substr(md5($file), 0, 8);
    }

    public static function apply(string $source, string $file): string
    {
        if (str_starts_with($source, '#!')) {
            // PHP skips "#!" only in the script it starts; an included file would print it.
            $end = strpos($source, "\n");
            $source = '<?php ?>' . ($end === false ? '' : substr($source, $end));
        }
        // PHP warns about the file itself when it compiles it.
        $level = error_reporting(0);
        try {
            $run = new self($source, $file);
            $new = $run->run();
            token_get_all($new, TOKEN_PARSE);           // throws if we broke the syntax
            return $new;
        } catch (\Throwable $error) {
            try {
                token_get_all($source, TOKEN_PARSE);
                PyflowlensRecorder::complain("could not record $file, so it runs unchanged ({$error->getMessage()})");
            } catch (\Throwable $ignored) {
                // The file has its own syntax error, which PHP is about to report.
            }
            return $source;
        } finally {
            error_reporting($level);
        }
    }

    private static function context(string $type, bool $statement = false, bool $start = false): array
    {
        return ['type' => $type, 'statement' => $statement, 'start' => $start, 'function' => null,
            'class' => null, 'case' => false, 'ternary' => 0, 'loop' => null, 'owner' => null,
            'line' => 0, 'byRef' => false, 'self' => 'null', 'trait' => false];
    }

    private static function holds(array $context): bool
    {
        return in_array($context['type'], ['file', 'func', 'block', 'switch'], true);
    }

    private function token(int $position): ?array
    {
        return $position >= 0 && $position < count($this->sig) ? $this->tokens[$this->sig[$position]] : null;
    }

    private function id(int $position): int
    {
        return $this->token($position)[0] ?? 0;
    }

    private function isName(int $p, array $context): bool
    {
        if (!ctype_alpha(substr($this->token($p)[1], 0, 1))) {
            return false;
        }
        $previous = $this->id($p - 1);
        return in_array($previous, [T_FUNCTION, T_CONST, T_OBJECT_OPERATOR, T_NULLSAFE_OBJECT_OPERATOR,
                T_DOUBLE_COLON], true)
            || (($this->token($p - 1)[1] ?? '') === '&' && $this->id($p - 2) === T_FUNCTION)
            || ($context['type'] === 'class' && ($previous === 44 || $this->id($p + 1) === 61))
            || ($context['type'] === 'brackets' && $this->id($p + 1) === 58);      // a named argument
    }

    private static function opens(int $id): bool
    {
        return $id === 40 || $id === 91 || $id === 123 || $id === T_CURLY_OPEN
            || $id === T_DOLLAR_OPEN_CURLY_BRACES || $id === T_ATTRIBUTE;
    }

    private static function closes(int $id): bool
    {
        return $id === 41 || $id === 93 || $id === 125;
    }

    private function run(): string
    {
        $line = 1;
        foreach (token_get_all($this->source) as $i => $token) {
            $token = is_array($token) ? $token : [ord($token), $token, $line];
            $line = $token[2] + substr_count($token[1], "\n");
            $this->tokens[] = $token;
            if ($token[0] !== T_WHITESPACE && $token[0] !== T_COMMENT && $token[0] !== T_DOC_COMMENT) {
                $this->sig[] = $i;
            }
        }
        $count = count($this->sig);
        // Nothing may follow "namespace X { }", so such a file reports only its functions.
        for ($p = 0; $p < $count; $p++) {
            if ($this->id($p) === T_NAMESPACE && ($this->id($p + 1) === 123 || $this->id($p + 2) === 123)) {
                $this->topAllowed = false;
            }
        }

        $this->stack = [self::context('file', false, true)];
        $header = null;                 // [keyword, position of its ")", line]
        $enum = defined('T_ENUM') ? T_ENUM : -1;
        $readonly = defined('T_READONLY') ? T_READONLY : -1;

        for ($p = 0; $p < $count; $p++) {
            $i = $this->sig[$p];
            $id = $this->tokens[$i][0];
            $previous = $this->id($p - 1);
            $n = count($this->stack) - 1;       // the context this token is in
            if ($this->isName($p, $this->stack[$n])) {
                $id = T_STRING;         // e.g. "function return()": a keyword used as a name
            }

            if ($id === T_HALT_COMPILER) {
                // The program reads its own file from a fixed position, so leave it be.
                return $this->source;
            }

            if ($this->stack[$n]['start'] && self::holds($this->stack[$n])) {
                if ($id === T_CASE || $id === T_DEFAULT) {
                    $this->stack[$n]['case'] = true;
                }
                if (!in_array($id, self::PASSING, true) && $id !== 123) {
                    $quiet = $id === 125 || $id === 59 || $id === T_CLOSE_TAG || $id === T_INLINE_HTML
                        || $id === $enum || $id === $readonly || in_array($id, self::QUIET, true)
                        || ($id === T_WHILE && $this->isTail($p));
                    if (!$quiet) {
                        $this->report($i, $this->tokens[$i][2]);
                    }
                    $this->stack[$n]['start'] = false;
                }
            }

            if ($this->stack[$n]['case']) {
                if ($id === 63) {                               // ?
                    $this->stack[$n]['ternary']++;
                } elseif ($id === 58 && $this->stack[$n]['ternary'] > 0) { // :
                    $this->stack[$n]['ternary']--;
                } elseif ($id === 58 || $id === 59) {
                    $this->stack[$n]['case'] = false;
                    $this->stack[$n]['start'] = true;
                    continue;
                }
            }

            if ($id === T_CURLY_OPEN || $id === T_DOLLAR_OPEN_CURLY_BRACES) {
                $this->stack[] = self::context('interp');
            } elseif ($id === 40 || $id === 91 || $id === T_ATTRIBUTE) {
                $brackets = self::context('brackets');
                $before = $this->id($p - 2);
                if ($id === 40 && in_array($previous, self::HEADERS, true) && !in_array($before,
                        [T_FUNCTION, T_OBJECT_OPERATOR, T_NULLSAFE_OBJECT_OPERATOR, T_DOUBLE_COLON], true)) {
                    $brackets['owner'] = $previous;
                    $brackets['line'] = $this->token($p - 1)[2];
                }
                $this->stack[] = $brackets;
            } elseif ($id === 41 || $id === 93) {
                $closed = $this->pop();
                if ($closed['owner'] !== null) {
                    $header = [$closed['owner'], $p, $closed['line']];
                }
            } elseif ($id === 123) {
                $this->stack[] = $this->brace($p, $header);
            } elseif ($id === 125) {
                $this->closeBrace($p, $this->pop());
            } elseif ($id === 59) {                             // ;
                $this->stack[$n]['function'] = null;             // an abstract method has no body
                $this->stack[$n]['trait'] = false;
                if (self::holds($this->stack[$n])) {
                    $this->stack[$n]['start'] = true;
                }
            } elseif ($id === 58) {                             // : as in "if (...):"
                if (self::holds($this->stack[$n]) && (($header && $header[1] === $p - 1) || $previous === T_ELSE)) {
                    $this->stack[$n]['start'] = true;
                }
            } elseif ($id === T_CLOSE_TAG || $id === T_INLINE_HTML) {
                if (self::holds($this->stack[$n])) {
                    $this->stack[$n]['start'] = true;
                }
            } elseif ($id === T_FUNCTION && $previous !== T_USE) {
                $next = $p + 1;
                $byRef = ($this->token($next)[1] ?? '') === '&';
                $next += $byRef ? 1 : 0;
                $this->stack[$n]['function'] = ['line' => $this->tokens[$i][2], 'byRef' => $byRef,
                    'statement' => $this->id($next) !== 40,
                    'method' => $this->id($next) !== 40 && $this->stack[$n]['type'] === 'class'];
            } elseif (($id === T_CLASS || $id === T_INTERFACE || $id === T_TRAIT || $id === $enum)
                    && !in_array($previous, [T_DOUBLE_COLON, T_FUNCTION, T_OBJECT_OPERATOR,
                        T_NULLSAFE_OBJECT_OPERATOR, T_CONST], true)) {
                $this->stack[$n]['class'] = $this->id($p + 1) === T_STRING;    // named, not "new class"
            } elseif ($id === T_USE && $this->stack[$n]['type'] === 'class') {
                $this->stack[$n]['trait'] = true;                // a "{" now lists a trait's changes
            } elseif ($id === T_DOUBLE_ARROW && $this->stack[$n]['type'] === 'hooks') {
                $this->stack[$n]['function'] = null;             // "get => ...;" has no body
            } elseif ($id === T_STRING && $this->stack[$n]['type'] === 'hooks'
                    && in_array(strtolower($this->tokens[$i][1]), ['get', 'set'], true)) {
                // A property hook (PHP 8.4) is a method, though it never says "function".
                $this->stack[$n]['function'] = ['line' => $this->tokens[$i][2], 'statement' => false,
                    'byRef' => ($this->token($p - 1)[1] ?? '') === '&', 'method' => true];
            } elseif ($id === T_RETURN) {
                $this->wrapReturn($p);
            } elseif (($id === T_STRING || $id === T_NAME_FULLY_QUALIFIED)
                    && strcasecmp(ltrim($this->tokens[$i][1], '\\'), 'get_defined_vars') === 0
                    && !in_array($previous, [T_OBJECT_OPERATOR, T_DOUBLE_COLON, T_FUNCTION], true)
                    && $this->id($p + 1) === 40 && $this->id($p + 2) === 41) {
                // The program should not find our variables among its own.
                $this->before[$i] = ($this->before[$i] ?? '') . '\\PyflowlensRecorder::mine(';
                $end = $this->sig[$p + 2];
                $this->after[$end] = ($this->after[$end] ?? '') . ')';
            }
        }

        if ($this->topUsed) {
            $last = end($this->tokens);
            $end = "\\PyflowlensRecorder::end({$this->top}??null,\\get_defined_vars());";
            $html = $last[0] === T_CLOSE_TAG || $last[0] === T_INLINE_HTML;
            $this->after[array_key_last($this->tokens)] =
                ($this->after[array_key_last($this->tokens)] ?? '') . ($html ? "<?php $end" : "\n$end");
        }

        $out = '';
        foreach ($this->tokens as $i => $token) {
            $out .= ($this->before[$i] ?? '') . $token[1] . ($this->after[$i] ?? '');
        }
        return $out;
    }

    private function pop(): array
    {
        if (count($this->stack) < 2) {
            throw new RuntimeException('unbalanced brackets');
        }
        return array_pop($this->stack);
    }

    /** The innermost function around the current token, or null at file level. */
    private function enclosing(): ?array
    {
        for ($n = count($this->stack) - 1; $n >= 0; $n--) {
            if ($this->stack[$n]['type'] === 'func') {
                return $this->stack[$n];
            }
        }
        return null;
    }

    /** Is this `while (...);`, the end of a do-while? */
    private function isTail(int $p): bool
    {
        $depth = 0;
        for ($q = $p + 1; $q < count($this->sig); $q++) {
            $id = $this->id($q);
            $depth += self::opens($id) ? 1 : (self::closes($id) ? -1 : 0);
            if ($depth === 0) {
                return $this->id($q + 1) === 59 || $this->id($q + 1) === T_CLOSE_TAG;
            }
        }
        return false;
    }

    private function report(int $i, int $line): void
    {
        $function = $this->enclosing();
        if ($function) {
            $code = "\\PyflowlensRecorder::\$full||\\PyflowlensRecorder::line(\$__pfl,$line,\\get_defined_vars(),{$function['self']});";
        } elseif ($this->topAllowed) {
            $this->topUsed = true;
            $code = "\\PyflowlensRecorder::\$full||\\PyflowlensRecorder::top({$this->top},__FILE__,$line,\\get_defined_vars());";
        } else {
            return;
        }
        $this->before[$i] = ($this->before[$i] ?? '') . $code;
    }

    /** Does the body opening at `$p` mention `$this`? */
    private function mentionsThis(int $p): bool
    {
        $depth = 0;
        for ($q = $p; $q < count($this->sig); $q++) {
            $id = $this->id($q);
            $depth += self::opens($id) ? 1 : (self::closes($id) ? -1 : 0);
            if ($depth === 0) {
                return false;
            }
            if ($id === T_VARIABLE && $this->token($q)[1] === '$this') {
                return true;
            }
        }
        return false;
    }

    private function brace(int $p, ?array $header): array
    {
        $i = $this->sig[$p];
        $n = count($this->stack) - 1;
        $context = $this->stack[$n];
        $previous = $this->id($p - 1);
        if ($context['function'] !== null) {
            $found = $context['function'];
            $this->stack[$n]['function'] = null;
            $function = self::context('func', $found['statement'], true);
            $function['byRef'] = $found['byRef'];
            // A closure that never says $this must stay one that can be unbound.
            if ($found['method'] || $this->mentionsThis($p)) {
                $function['self'] = 'isset($this)?$this:null';
            }
            $this->after[$i] = "\$__pfl=\\PyflowlensRecorder::enter(__FILE__,__METHOD__,{$found['line']},"
                . "\\get_defined_vars(),{$function['self']});try{";
            return $function;
        }
        if ($context['class'] !== null) {
            $this->stack[$n]['class'] = null;
            return self::context('class', $context['class']);
        }
        if ($header && $header[1] === $p - 1) {
            if ($header[0] === T_MATCH) {
                return self::context('match');
            }
            $block = self::context($header[0] === T_SWITCH ? 'switch' : 'block', true, true);
            if (in_array($header[0], [T_FOR, T_FOREACH, T_WHILE], true)) {
                $block['loop'] = $header[2];
            }
            return $block;
        }
        // After a property or a promoted parameter, "{" opens its hooks.
        if (in_array($context['type'], ['class', 'brackets'], true) && !$context['trait']
                && !in_array($previous, [T_OBJECT_OPERATOR, T_NULLSAFE_OBJECT_OPERATOR, T_DOUBLE_COLON,
                    T_NS_SEPARATOR, 36], true)) {
            return self::context('hooks');
        }
        if (in_array($previous, [T_ELSE, T_DO, T_TRY, T_FINALLY, T_NAMESPACE], true)
                || $this->id($p - 2) === T_NAMESPACE) {
            return self::context('block', true, true);
        }
        if (in_array($previous, [T_OBJECT_OPERATOR, T_NULLSAFE_OBJECT_OPERATOR, T_DOUBLE_COLON,
                T_NS_SEPARATOR, 36], true) || !self::holds($context) || !$context['start']) {
            return self::context('expression');
        }
        return self::context('block', true, true);        // a block on its own
    }

    private function closeBrace(int $p, array $closed): void
    {
        $i = $this->sig[$p];
        // Is it safe to add a statement just before this "}"?
        $safe = in_array($this->id($p - 1), [59, 123, 125, 58, T_OPEN_TAG, T_CLOSE_TAG, T_INLINE_HTML], true);
        if ($closed['type'] === 'func') {
            $last = $safe ? "\\PyflowlensRecorder::keep(\$__pfl,\\get_defined_vars(),{$closed['self']});" : '';
            $this->before[$i] = ($this->before[$i] ?? '') . $last
                . "}catch(\\Throwable \$__pfe){\\PyflowlensRecorder::raise(\$__pfl,\$__pfe);throw \$__pfe;}"
                . "finally{\\PyflowlensRecorder::leave(\$__pfl);}";
        } elseif ($closed['loop'] !== null && $safe) {
            $this->report($i, $closed['loop']);        // back to the top of the loop
        }
        $n = count($this->stack) - 1;
        if ($closed['statement'] && self::holds($this->stack[$n])) {
            $this->stack[$n]['start'] = true;
        }
    }

    private function wrapReturn(int $p): void
    {
        $function = $this->enclosing();
        if (($function && $function['byRef']) || (!$function && !$this->topAllowed)) {
            return;                     // returned by reference, which a call would break
        }
        if ($this->id($p + 1) === 59 || $this->id($p + 1) === T_CLOSE_TAG) {
            return;                     // a bare "return;"
        }
        $depth = 0;
        for ($q = $p + 1; $q < count($this->sig); $q++) {
            $id = $this->id($q);
            if ($depth === 0 && ($id === 59 || $id === T_CLOSE_TAG)) {
                break;
            }
            $depth += self::opens($id) ? 1 : (self::closes($id) ? -1 : 0);
        }
        $line = $this->token($p)[2];
        if ($function) {
            $call = " \\PyflowlensRecorder::ret(\$__pfl,$line,\\get_defined_vars(),{$function['self']},";
        } else {
            $this->topUsed = true;
            $call = " \\PyflowlensRecorder::topRet({$this->top}??null,$line,\\get_defined_vars(),";
        }
        $first = $this->sig[$p];
        $last = $this->sig[$q - 1];
        $this->after[$first] = ($this->after[$first] ?? '') . $call;
        $this->after[$last] = ($this->after[$last] ?? '') . ')';
    }
}
