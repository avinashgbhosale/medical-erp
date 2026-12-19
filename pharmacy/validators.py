import re

from django.core.exceptions import ValidationError

from pharmacy.models import INDIAN_STATES

GSTIN_PATTERN = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
STATE_CODES = {
    state: label.split("-", 1)[0].strip()
    for state, label in INDIAN_STATES
}


def validate_gstin(value, state=None):
    gstin = str(value or "").strip().upper()
    if not GSTIN_PATTERN.fullmatch(gstin):
        raise ValidationError("Enter a valid 15-character GSTIN.")
    if state:
        state_name = str(state).strip()
        state_code = STATE_CODES.get(state_name)
        if state_code is None:
            state_code = next(
                (
                    code
                    for name, code in STATE_CODES.items()
                    if state_name.casefold() == code.casefold()
                ),
                None,
            )
        if state_code and gstin[:2] != state_code:
            raise ValidationError("GSTIN state code does not match the selected state.")
