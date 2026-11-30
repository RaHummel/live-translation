import contextlib
import os
import sys

if sys.platform == 'win32':
    # vcpkg is commonly installed outside the current PATH. Include its
    # default location even when VCPKG_PATH is not set.
    vcpkg_path = os.environ.get('VCPKG_PATH', r'C:\tools\vcpkg')
    vcpkg_bin = os.path.join(vcpkg_path, 'installed', 'x64-windows', 'bin')
    if os.path.isdir(vcpkg_bin):
        os.environ['PATH'] = vcpkg_bin + os.pathsep + os.environ.get('PATH', '')
        with contextlib.suppress(Exception):
            os.add_dll_directory(vcpkg_bin)

    # Also add current directory as a fallback
    with contextlib.suppress(Exception):
        os.add_dll_directory(os.getcwd())
