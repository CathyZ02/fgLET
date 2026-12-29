"""Compatibility import for programs using the FgLET module."""
import sys
import platform
import sysconfig
if (sys.implementation.name != "cpython" or sys.version_info[:2] != (3, 13)
        or sysconfig.get_config_var("Py_GIL_DISABLED") or sys.platform != "linux"
        or platform.machine() != "x86_64"):
    raise ImportError("This fgLET build requires CPython 3.13 with the GIL on x86-64 Linux")
import libfglet

if __name__ == "__main__":
    from solve import main
    sys.exit(main())
else:
    sys.modules[__name__] = libfglet
