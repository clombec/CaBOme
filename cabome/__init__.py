# SPDX-License-Identifier: AGPL-3.0-or-later
"""
cabome

CaBOme ("Cab'Home"): CaBO's local connector. It runs at the cabinet and gives
CaBO, in DUL, what only exists there: the camera's photos today; later the
sterilizer, printers, local applications…
"""
from importlib.metadata import PackageNotFoundError, version as _package_version

try:
    __version__ = _package_version("cabome")
except PackageNotFoundError:  # pragma: no cover - run from a source checkout
    __version__ = "0.0.0"
