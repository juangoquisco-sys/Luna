"""Compatibility package for the current workspace layout.

This project lives in a folder named ``luna`` and also keeps the real Python
package inside ``luna/``. Extending ``__path__`` lets imports such as
``luna.monitoring`` resolve to the inner package without moving files around.
"""

from pathlib import Path


_PACKAGE_DIR = Path(__file__).resolve().parent
_INNER_PACKAGE_DIR = _PACKAGE_DIR / "luna"

if _INNER_PACKAGE_DIR.is_dir():
    __path__.append(str(_INNER_PACKAGE_DIR))
