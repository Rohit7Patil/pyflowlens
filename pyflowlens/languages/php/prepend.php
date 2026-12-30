<?php
// Loaded ahead of every PHP script through auto_prepend_file.

require_once __DIR__ . '/recorder.php';

if (PyflowlensRecorder::start()) {
    // A prepend file the project already had still runs.
    if ($__pfl_own = getenv('PYFLOWLENS_PREPEND')) {
        require_once $__pfl_own;
    }
    // PHP opened the script it was asked to run before we could see it, so run it from here.
    $__pfl_script = PyflowlensRecorder::takes($_SERVER['SCRIPT_FILENAME'] ?? '');
    if ($__pfl_script !== null) {
        try {
            require $__pfl_script;
        } catch (\Throwable $__pfl_error) {
            // Handled here: left to PHP, the script would then run a second time.
            PyflowlensRecorder::uncaught($__pfl_error);
        }
        exit;
    }
}
