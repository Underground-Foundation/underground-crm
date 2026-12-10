import json
from collections.abc import (
    Iterable,
    Iterator,
)
from typing import Any

from django import forms
from django.core.exceptions import ValidationError
from django.utils.translation import gettext_lazy as _

from underground_crm.models.filter import (
    FIELD_OPERATORS,
    ID_FIELD,
    INTERACTION_BETWEEN_OPERATOR,
    INTERACTION_FIELD,
    INTERACTION_UNTIL_KEY,
    MAX_ID_DIVISOR,
    MEMBERSHIP_ANY_TYPE,
    MEMBERSHIP_FIELD,
    MEMBERSHIP_SINCE_KEY,
    MEMBERSHIP_SINCE_OPERATOR,
    MEMBERSHIP_START_DATE_KEY,
    MEMBERSHIP_START_DATE_LOOKUPS,
    MIN_ID_DIVISOR,
    PERSON_FILTER_FIELDS,
    PeopleFilter,
    parse_id_division,
    parse_membership_since,
    parse_membership_type_id,
    parse_rule_date,
)
from underground_crm.models.membership import MembershipType


class QueryBuilderWidget(forms.Textarea):
    """
    Replaces the raw JSONField textarea with a visual AND/OR query builder.

    The textarea is hidden; JavaScript reads its value on page load to
    pre-populate the builder, then serialises the builder state back into
    the textarea on form submit so Django's normal form machinery saves it.
    """

    class Media:
        css = {"all": ("underground_crm/css/query_builder.css",)}
        js = ("underground_crm/js/query_builder.js",)

    def build_attrs(self, base_attrs, extra_attrs=None):
        attrs = super().build_attrs(base_attrs, extra_attrs)
        attrs["class"] = (attrs.get("class") or "") + " query-builder-source"
        attrs["style"] = "display:none"
        attrs["data-fields"] = json.dumps(
            [{"id": f[0], "label": str(f[1]), "type": f[2]} for f in PERSON_FILTER_FIELDS]
        )
        attrs["data-operators"] = json.dumps(
            {
                ftype: [
                    {"id": op_id, "label": str(label), "has_value": has_value}
                    for op_id, label, has_value in ops
                ]
                for ftype, ops in FIELD_OPERATORS.items()
            }
        )
        attrs["data-membership-type-placeholder"] = str(_("Choose a membership type"))
        # Offered before the types themselves, for a condition met by a membership of any type.
        attrs["data-any-membership-type"] = json.dumps(
            {"id": MEMBERSHIP_ANY_TYPE, "label": str(_("Any membership type"))}
        )
        # The word between the two dates of "had an interaction between".
        attrs["data-period-conjunction"] = str(_("and"))
        # The words between the divisor and the remainder of an ID condition.
        attrs["data-remainder-conjunction"] = str(_("leaves a remainder of"))
        return attrs


def build_query_builder_widget(
    people_filters: Iterable[PeopleFilter], *, is_read_only: bool = False
) -> QueryBuilderWidget:
    """
    Build the query builder, offering these filters to be embedded in the one being edited.

    When is_read_only is true, the builder shows the criteria with the same labels, but none
    of its controls can be changed.
    """
    attrs: dict[str, Any] = {
        "rows": 6,
        "data-people-filters": json.dumps(
            [{"id": str(f.pk), "label": f.name} for f in people_filters]
        ),
        "data-membership-types": json.dumps(
            [{"id": str(t.pk), "label": t.name} for t in MembershipType.objects.all()]
        ),
    }
    if is_read_only:
        attrs["disabled"] = True
    return QueryBuilderWidget(attrs=attrs)


def _rules_on(node: dict[str, Any], field: str) -> Iterator[dict[str, Any]]:
    """Yield every condition on the given field in a criteria tree, however deeply nested."""
    for rule in node.get("rules", []):
        if rule.get("field") == field:
            yield rule
        elif "rules" in rule:
            yield from _rules_on(rule, field)


class PeopleFilterAdminForm(forms.ModelForm):
    class Meta:
        model = PeopleFilter
        fields = ["name", "description", "criteria"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if "criteria" not in self.fields:
            # When the user may view the filter but not change it, the Django admin builds this
            # form without the criteria field. PeopleFilterAdmin.readable_criteria shows them
            # instead.
            return
        current_pk = self.instance.pk if self.instance and self.instance.pk else None
        qs = PeopleFilter.objects.order_by("-updated_at")
        if current_pk:
            qs = qs.exclude(pk=current_pk)
        self.fields["criteria"].widget = build_query_builder_widget(qs)

    def clean_criteria(self) -> dict[str, Any]:
        """
        Require a membership condition to name an existing type or any type, and a time or date
        if it needs one, require an interaction condition to give a valid period, and
        require an ID condition to give a divisor and a remainder that it can leave.
        """
        criteria: dict[str, Any] = self.cleaned_data["criteria"]
        for rule in _rules_on(criteria, MEMBERSHIP_FIELD):
            membership_type_id = parse_membership_type_id(rule.get("value"))
            if rule.get("value") != MEMBERSHIP_ANY_TYPE and (
                membership_type_id is None
                or not MembershipType.objects.filter(pk=membership_type_id).exists()
            ):
                raise ValidationError(_("Choose a membership type for each membership condition."))
            if (
                rule.get("operator") == MEMBERSHIP_SINCE_OPERATOR
                and parse_membership_since(rule.get(MEMBERSHIP_SINCE_KEY)) is None
            ):
                raise ValidationError(
                    _('Choose a time for each "has active membership since" condition.')
                )
            if (
                rule.get("operator") in MEMBERSHIP_START_DATE_LOOKUPS
                and parse_rule_date(rule.get(MEMBERSHIP_START_DATE_KEY)) is None
            ):
                raise ValidationError(
                    _("Choose a start date for each membership condition that needs one.")
                )
        for rule in _rules_on(criteria, INTERACTION_FIELD):
            first_date = parse_rule_date(rule.get("value"))
            if first_date is None:
                raise ValidationError(_("Choose a date for each interaction condition."))
            if rule.get("operator") == INTERACTION_BETWEEN_OPERATOR:
                last_date = parse_rule_date(rule.get(INTERACTION_UNTIL_KEY))
                if last_date is None:
                    raise ValidationError(
                        _('Choose an end date for each "had an interaction between" condition.')
                    )
                if last_date < first_date:
                    raise ValidationError(
                        _(
                            'The end date of a "had an interaction between" condition '
                            "cannot come before its start date."
                        )
                    )
        for rule in _rules_on(criteria, ID_FIELD):
            if parse_id_division(rule) is None:
                raise ValidationError(
                    _(
                        "Each UUID condition needs a whole number from %(minimum)d to "
                        "%(maximum)d to divide by, and a remainder from 0 to one less "
                        "than that number."
                    ),
                    params={"minimum": MIN_ID_DIVISOR, "maximum": MAX_ID_DIVISOR},
                )
        return criteria
