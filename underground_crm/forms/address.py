"""
The structured address question shared by visitor-facing forms (a
RegistrationPage's address blocks) and the Wagtail admin (an EventPage's
venue). It imports no models, so that models.pages can use it.
"""

from typing import (
    Any,
    NamedTuple,
)

from django import forms

from ..widgets import (
    ADDRESS_COMPONENTS,
    StructuredAddressWidget,
)


class SubmittedAddress(NamedTuple):
    """The visitor's answer to one structured address question: the component
    values as typed (or as filled in from a picked autocomplete suggestion),
    plus the picked suggestion's G-NAF ID — empty when nothing was picked, or
    when the visitor edited the components after picking."""

    line1: str
    line2: str
    line3: str
    city: str
    state: str
    postcode: str
    gnaf_id: str


class StructuredAddressField(forms.MultiValueField):
    """
    An address question collected as its separate components (see
    StructuredAddressWidget), cleaning to a SubmittedAddress — or to None when
    the visitor left every visible component blank, which counts as "no
    answer" just like an untouched text input.
    """

    widget = StructuredAddressWidget

    def __init__(self, **kwargs: Any) -> None:
        # One CharField per visible component, plus the hidden G-NAF ID.
        # Nothing is individually required: the form's questions are all
        # optional, and a partial manual address is still worth recording.
        fields = [forms.CharField(required=False) for _component in ADDRESS_COMPONENTS] + [
            forms.CharField(required=False)
        ]
        super().__init__(fields=fields, require_all_fields=False, required=False, **kwargs)

    def compress(self, data_list: list[str]) -> SubmittedAddress | None:
        if not data_list:
            return None
        submitted = SubmittedAddress(
            *((value or "").strip() for value in data_list),
        )
        if not any(getattr(submitted, component.name) for component in ADDRESS_COMPONENTS):
            # A G-NAF ID without any visible content is not an answer.
            return None
        return submitted
