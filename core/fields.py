import re

from django.core.exceptions import ValidationError
from django.db import models

NAME_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]*$", re.IGNORECASE)

# Device names Windows refuses as file/folder names (with or without extension).
WINDOWS_RESERVED = frozenset(
    {"con", "prn", "aux", "nul"}
    | {f"com{i}" for i in range(1, 10)}
    | {f"lpt{i}" for i in range(1, 10)}
)


class _NameValidator:
    """Base: carries the field name so errors say which field failed."""

    def __init__(self, label="name"):
        self.label = label

    def __eq__(self, other):
        return type(self) is type(other)

    def __hash__(self):
        return hash(type(self))


class PathSafeNameValidator(_NameValidator):
    def __call__(self, value):
        if not NAME_PATTERN.fullmatch(value or ""):
            raise ValidationError(
                f"{self.label}: only letters, digits, '_' and '-' are allowed "
                "(a-z, 0-9, _ -), and it must start with a letter or digit.",
                code="invalid_name",
            )


class ReservedNameValidator(_NameValidator):
    def __call__(self, value):
        if (value or "").lower() in WINDOWS_RESERVED:
            raise ValidationError(
                f"{self.label}: '{value}' is a reserved system name and cannot be "
                "used (con, prn, aux, nul, com1-9, lpt1-9).",
                code="reserved_name",
            )


def clean_name_part(value, label):
    """Normalise (strip + lowercase) and validate a free-text path component.

    Empty is allowed: whether a part is required is the naming rules' business.
    """
    value = (value or "").strip().lower()
    if value:
        PathSafeNameValidator(label)(value)
        ReservedNameValidator(label)(value)
    return value


class NameField(models.CharField):
    """
    A short identifier that ends up in file and folder names.

    Stored lowercase and stripped; accepts only [a-z0-9_-] starting with a
    letter or digit, and refuses Windows reserved device names. Validators run
    on input that may still be mixed-case, so the regex is case-insensitive.
    """

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("max_length", 100)
        super().__init__(*args, **kwargs)
        # Appended to the cached list (not passed as validators=) so migrations
        # don't serialise them.
        self.validators.extend([PathSafeNameValidator(), ReservedNameValidator()])

    def contribute_to_class(self, cls, name, private_only=False):
        super().contribute_to_class(cls, name, private_only)
        for validator in self.validators:
            if isinstance(validator, _NameValidator):
                validator.label = name

    def to_python(self, value):
        value = super().to_python(value)
        return value.strip().lower() if isinstance(value, str) else value

    def pre_save(self, model_instance, add):
        value = getattr(model_instance, self.attname)
        if isinstance(value, str):
            value = value.strip().lower()
            setattr(model_instance, self.attname, value)
        return value


def validate_relative_dir(value, label="root_dir"):
    """
    A folder path relative to a storage root: '/'-separated segments that each follow
    the NameField rules. No leading '/' or '\\', no drive letter, no '..', no empty
    segments. Blank is allowed here (the model fills in a default).
    """
    if not value:
        return
    if value.startswith(("/", "\\")):
        raise ValidationError(f"{label}: must be relative, not start with a slash.", code="absolute_path")
    if re.match(r"^[A-Za-z]:", value):
        raise ValidationError(f"{label}: must not start with a drive letter.", code="drive_letter")
    for segment in value.split("/"):
        if segment in (".", ".."):
            raise ValidationError(f"{label}: '.' and '..' are not allowed.", code="dot_segment")
        if not NAME_PATTERN.fullmatch(segment):
            raise ValidationError(
                f"{label}: each folder may use only letters, digits, '_' and '-' "
                "(and must start with a letter or digit); separate folders with '/'.",
                code="invalid_name",
            )
        if segment.lower() in WINDOWS_RESERVED:
            raise ValidationError(f"{label}: '{segment}' is a reserved name on Windows.", code="reserved_name")
