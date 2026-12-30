###############
 Build Command
###############

.. note::

   If you are unfamiliar with the the find command yet, please read the :doc:`find` first.

This page explains the process of build apps, and how to use the ``idf-build-apps build`` command to build apps in the projects.

.. note::

   For detailed list of arguments, please refer to the :class:`~idf_build_apps.args.BuildArguments` reference.

*************************
 Basic ``build`` Command
*************************

.. code:: shell

   idf-build-apps build

****************************
 Building Apps Concurrently
****************************

Use ``--build-concurrency`` (``build_concurrency`` in configuration or in :func:`~idf_build_apps.main.build_apps`) to set the maximum number of apps built at once in one invocation. The default is ``1``. If you also use ``--parallel-count`` and ``--parallel-index``, concurrency applies only within the selected shard.

.. code:: shell

   idf-build-apps build --build-concurrency 4 --keep-going

Apps that share a source directory (including different configurations or targets) or overlap in their work or output paths build one at a time. Use distinct build directories if you want to retain each app's artifacts. Dry runs remain sequential. Custom app implementations should not change the process's working directory or environment while building concurrently.

Concurrent builds can interleave console output; per-app log files still receive only their own output. Without ``--keep-going``, a failed build stops new apps from starting, but builds already started finish and are included in the reports. The command returns a nonzero exit code if any app fails.

``--build-concurrency`` limits the number of apps that build at once, not the number of jobs within each app. To limit CPU usage, set ``IDF_PY_BUILD_JOBS`` in the environment when using a version of ESP-IDF that supports it; otherwise ``idf.py`` uses the build tool's defaults. Legacy Make apps retain their existing CPU-count-based ``-j`` setting.

*****************************
 ``build`` With Placeholders
*****************************

Besides of the :ref:`placeholders supported in find command <find-placeholders>`, the build command also supports the following placeholders:

-  ``@i``: Would be replaced by the build index.
-  ``@p``: Would be replaced by the parallel build index.

*******************************
 ``build`` With Warnings Check
*******************************

You may use `--check-warnings` to enable this check. If any warning is captured while the building process, the exit code would turn to a non-zero value. Besides, `idf-build-apps` provides CLI options `--ignore-warnings-str` and `--ignore-warnings-file` to let you bypass some false alarms.

By default, lines containing ``error:`` or ``warning:`` (case-insensitive) and CMake diagnostic headers such as ``CMake Deprecation Warning at CMakeLists.txt:1 (cmake_minimum_required):`` are treated as errors or warnings. Warnings that a project prints with the CMake ``message()`` command, whose headers end with ``(message):``, are not. You may use `--fail-on-log-regex` to customize this pattern.

CMake diagnostics are logged with their message text, not just the header. If the build succeeds but fails the warning check, the log reports that result without printing the successful build's tail.

If the build command itself fails, the build log excerpt shows up to 25 lines around the first recognizable error. If that error is already near the end, or none is recognized, the excerpt shows the last 25 lines instead.

***************************
 ``build`` With Debug Mode
***************************

Build progress is logged at ``INFO`` by default. Use ``-v`` to include debug details, ``-q`` for warnings and errors, or ``-qq`` for errors only; ``-v`` and ``-q`` offset each other. Logs go to stderr (or to ``--log-file`` in plain text), and the build summary goes to stdout. Use ``--no-color`` or a non-empty ``NO_COLOR`` to disable color, or a non-empty ``FORCE_COLOR`` to enable it when piping output.

Use ``--dry-run`` with ``-v`` to see the build process in detail without running the build. For example:

.. code:: shell

   idf-build-apps build -p . --recursive --target esp32 --dry-run -v --config "sdkconfig.ci.*="

For example, stderr shows discovery, debug details, and the per-app build progress:

.. code:: text

   [15:48:01] INFO     Searching for apps by target: esp32
   [15:48:01] DEBUG    Searching for apps in path . for target esp32
   ...
   [15:48:01] INFO     Found 2 apps in total in 0.03s
   [15:48:01] INFO     Processing 2 total apps: building apps 1-2
   [15:48:01] INFO     (1/2) Building app: (cmake) App ./test-1, target esp32, sdkconfig (default), build in ./test-1/build
   ...
   [15:48:01] INFO       skipped (0.00s, dry run)

   [15:48:01] INFO     (2/2) Building app: (cmake) App ./test-2, target esp32, sdkconfig (default), build in ./test-2/build
   ...
   [15:48:01] INFO       skipped (0.00s, dry run)
