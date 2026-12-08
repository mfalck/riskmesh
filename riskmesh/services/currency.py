"""
The workspace's currency (docs/CURRENCY.md), mixed into RiskService.

Every amount in a workspace is in one currency. It is kept in the data (CurrencySetting), with the
settings that are amounts too: the impact bands of the 1-5 score and the NIS2 threshold. Until a
workspace has one, the configuration's defaults apply ([scoring] currency and impact_bands, [nis2]
significant_loss). Exports say their currency, and a file in another currency is not imported.
"""

import re
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from ..domain import risk_model
from ..domain.errors import ConflictError, ValidationError
from ..domain.models import CurrencySetting

CODE = re.compile(r"^[A-Z]{3}$")


@dataclass(frozen=True)
class CurrencyDefaults:
    """What a workspace without its own currency setting uses (from the configuration)."""
    code: str = "DKK"
    impact_bands: Tuple[float, ...] = tuple(risk_model.DEFAULT_IMPACT_BANDS)
    significant_loss: Optional[float] = None


def check_code(code: Any) -> str:
    text = str(code or "").strip().upper()
    if not CODE.match(text):
        raise ValidationError(f"The currency must be an ISO 4217 code of three letters, e.g. DKK or EUR, not {code!r}.")
    return text


def check_bands(bands: Any) -> List[float]:
    try:
        values = [float(b) for b in bands or []]
    except (TypeError, ValueError) as e:
        raise ValidationError("impact_bands must be four amounts.") from e
    if len(values) != 4 or values[0] <= 0 or any(b <= a for a, b in zip(values, values[1:])):
        raise ValidationError("impact_bands must be four amounts above 0, each larger than the one before.")
    return values


class Currencies:
    """Mixin for RiskService. Comes first among its bases: `scoring` and `significant_loss` are read here."""

    if TYPE_CHECKING:
        repo: Any
        _scoring_defaults: Any

    currency_defaults: CurrencyDefaults = CurrencyDefaults()

    def currency_setting(self) -> Optional[CurrencySetting]:
        found = self.repo.list(CurrencySetting)
        return found[0] if found else None

    @property
    def currency_code(self) -> str:
        stored = self.currency_setting()
        return stored.code if stored else self.currency_defaults.code

    def currency(self) -> Dict[str, Any]:
        """The currency every amount is in, with the amounts that depend on it, and where it comes from."""
        stored = self.currency_setting()
        d = self.currency_defaults
        return {"code": stored.code if stored else d.code,
                "impact_bands": list(stored.impact_bands) if stored else list(d.impact_bands),
                "significant_loss": stored.significant_loss if stored else d.significant_loss,
                "confirmed": bool(stored and stored.confirmed),
                "source": "workspace" if stored else "configuration"}

    # -- the settings that are amounts: read from the currency setting -------------------------------

    @property
    def scoring(self) -> Any:
        """Likelihood bands from the configuration; impact bands (amounts) from the currency setting."""
        stored = self.currency_setting()
        base = self._scoring_defaults
        return replace(base, impact_bands=tuple(stored.impact_bands)) if stored and stored.impact_bands else base

    @scoring.setter
    def scoring(self, value: Any) -> None:
        self._scoring_defaults = value

    @property
    def significant_loss(self) -> Optional[float]:
        stored = self.currency_setting()
        return stored.significant_loss if stored else self.currency_defaults.significant_loss

    @significant_loss.setter
    def significant_loss(self, value: Optional[float]) -> None:
        self.currency_defaults = replace(self.currency_defaults, significant_loss=value)

    # -- validation, import ----------------------------------------------------------------------------

    def _validate_currency(self, e: CurrencySetting) -> None:
        e.code = check_code(e.code)
        e.impact_bands = check_bands(e.impact_bands)
        if e.significant_loss is not None and not float(e.significant_loss) > 0:
            raise ValidationError("significant_loss must be above 0.")
        if any(other.id != e.id for other in self.repo.list(CurrencySetting)):
            raise ConflictError("A workspace has one currency setting.")

    def _currency_import(self, data: Dict[str, Any], batch: Dict[Any, List[Any]], replace: bool) -> None:
        """
        Called by import_data. A file's amounts must be in the workspace's currency. A restore of
        everything (replace) brings its own setting along; a merge never changes it. A file that says
        nothing (an export from before currencies) is taken to be in the workspace's currency.
        """
        given = batch[CurrencySetting]
        if len(given) > 1:
            raise ValidationError("The file has more than one currency setting.")
        stated = given[0].code if given else data.get("currency")
        if replace and given:
            return
        if stated and check_code(stated) != self.currency_code:
            raise ConflictError(f"The file's amounts are in {stated}, this workspace's in {self.currency_code}. "
                                "Convert one of them first: amounts are never mixed.")
        current = self.currency_setting()
        batch[CurrencySetting] = [current] if current else []  # kept as it is


__all__ = ["Currencies", "CurrencyDefaults", "check_bands", "check_code"]
