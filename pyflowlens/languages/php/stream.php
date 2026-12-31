<?php
// Stands in for PHP's "file://" handling so project files can be read with the
// reporting calls added. Everything else is passed straight through.

final class PyflowlensStream
{
    public $context;
    private $handle;

    private const INCLUDING = 0x80;     // STREAM_OPEN_FOR_INCLUDE: opened by include or require

    public static function on(): void
    {
        stream_wrapper_unregister('file');
        stream_wrapper_register('file', self::class);
    }

    private static function off(): void
    {
        @stream_wrapper_restore('file');
    }

    /**
     * Call a file function the way PHP would have, without coming back here.
     * A warning it raises is passed on as coming from the program's line, not ours.
     */
    private function native(callable $call, bool $report = true): mixed
    {
        self::off();
        $warnings = [];
        set_error_handler(function (int $level, string $message) use (&$warnings): bool {
            $warnings[] = $message;
            return true;
        });
        try {
            $result = $call();
        } finally {
            restore_error_handler();
            self::on();
        }
        foreach ($report ? $warnings : [] as $message) {
            PyflowlensRecorder::warn($message);
        }
        return $result;
    }

    public function stream_open(string $path, string $mode, int $options, ?string &$opened): bool
    {
        self::off();
        try {
            $include = (bool) ($options & STREAM_USE_PATH);
            // PHP reports a failure itself; the program should not hear of it twice.
            PyflowlensRecorder::hush();
            try {
                $handle = $this->context ? fopen($path, $mode, $include, $this->context) : fopen($path, $mode, $include);
            } finally {
                restore_error_handler();
            }
            if (!$handle) {
                return false;
            }
            $real = realpath($path) ?: $path;
            $opened = $real;
            if (($options & self::INCLUDING) && !str_ends_with($real, '.phar') && PyflowlensRecorder::records($real)) {
                $code = PyflowlensInstrumenter::apply((string) stream_get_contents($handle), $real);
                fclose($handle);
                $handle = fopen('php://memory', 'w+b');
                fwrite($handle, $code);
                rewind($handle);
            }
            $this->handle = $handle;
            return true;
        } finally {
            self::on();
        }
    }

    public function stream_read(int $count): string|false { return fread($this->handle, $count); }
    public function stream_write(string $data): int|false { return fwrite($this->handle, $data); }
    public function stream_close(): void { fclose($this->handle); }
    public function stream_eof(): bool { return feof($this->handle); }
    public function stream_tell(): int|false { return ftell($this->handle); }
    public function stream_seek(int $offset, int $whence = SEEK_SET): bool { return fseek($this->handle, $offset, $whence) === 0; }
    public function stream_flush(): bool { return fflush($this->handle); }
    public function stream_stat(): array|false { return fstat($this->handle); }
    public function stream_truncate(int $size): bool { return ftruncate($this->handle, $size); }
    public function stream_lock(int $operation): bool { return $operation ? flock($this->handle, $operation) : true; }
    public function stream_cast(int $as) { return $this->handle ?: false; }

    public function stream_set_option(int $option, int $first, ?int $second): bool
    {
        return match ($option) {
            STREAM_OPTION_BLOCKING => stream_set_blocking($this->handle, (bool) $first),
            STREAM_OPTION_READ_TIMEOUT => stream_set_timeout($this->handle, $first, (int) $second),
            STREAM_OPTION_WRITE_BUFFER => stream_set_write_buffer($this->handle, (int) $second) === 0,
            STREAM_OPTION_READ_BUFFER => stream_set_read_buffer($this->handle, (int) $second) === 0,
            default => false,
        };
    }

    public function stream_metadata(string $path, int $option, mixed $value): bool
    {
        clearstatcache(true, $path);
        return $this->native(fn () => match ($option) {
            STREAM_META_TOUCH => touch($path, ...$value),
            STREAM_META_OWNER_NAME, STREAM_META_OWNER => chown($path, $value),
            STREAM_META_GROUP_NAME, STREAM_META_GROUP => chgrp($path, $value),
            STREAM_META_ACCESS => chmod($path, $value),
            default => false,
        });
    }

    public function url_stat(string $path, int $flags): array|false
    {
        self::off();
        try {
            // Checked first so that a missing file raises no warning of its own.
            if (!file_exists($path) && !is_link($path)) {
                return false;
            }
            return ($flags & STREAM_URL_STAT_LINK) ? @lstat($path) : @stat($path);
        } finally {
            self::on();
        }
    }

    private function change(callable $call, string $path, mixed ...$args): bool
    {
        clearstatcache(true, $path);
        $args = [$path, ...$args];
        if ($this->context) {
            $args[] = $this->context;
        }
        return (bool) $this->native(fn () => $call(...$args));
    }

    public function unlink(string $path): bool { return $this->change('unlink', $path); }
    public function rename(string $from, string $to): bool { clearstatcache(true, $to); return $this->change('rename', $from, $to); }
    public function rmdir(string $path, int $options): bool { return $this->change('rmdir', $path); }
    public function mkdir(string $path, int $mode, int $options): bool
    {
        return $this->change('mkdir', $path, $mode, (bool) ($options & STREAM_MKDIR_RECURSIVE));
    }

    public function dir_opendir(string $path, int $options): bool
    {
        // PHP reports a failure to open itself, so ours would be a second warning.
        $this->handle = $this->native(
            fn () => $this->context ? opendir($path, $this->context) : opendir($path), false);
        return (bool) $this->handle;
    }

    public function dir_readdir(): string|false { return readdir($this->handle); }
    public function dir_rewinddir(): bool { rewinddir($this->handle); return true; }
    public function dir_closedir(): bool { closedir($this->handle); return true; }
}
