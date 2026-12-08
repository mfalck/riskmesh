"""The configured logo (mixed into RiskService). See domain/branding.py."""

import logging
from typing import Optional

from ..domain.branding import Logo, read_logo

log = logging.getLogger(__name__)


class Branding:
    """Mixin for RiskService."""

    logo_path: Optional[str] = None  # set from [branding] logo (or the workspace's logo)

    def logo(self) -> Optional[Logo]:
        """The configured logo, or None. A file that has become unusable since start-up is left out (logged)."""
        if not self.logo_path:
            return None
        try:
            return read_logo(self.logo_path)
        except (OSError, ValueError) as e:
            log.warning("Logo left out: %s", e)
            return None
