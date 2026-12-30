<?php
// Given to PHP's built-in server in place of the project's router, because PHP
// does not apply auto_prepend_file to routers.

require_once __DIR__ . '/recorder.php';

PyflowlensRecorder::start();
// false tells the server to handle the request itself.
return ($__pfl_router = getenv('PYFLOWLENS_ROUTER')) ? require $__pfl_router : false;
