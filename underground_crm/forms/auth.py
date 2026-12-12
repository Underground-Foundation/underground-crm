from django import forms
from django.contrib.auth import (
    authenticate,
    get_user_model,
)
from django.contrib.auth.forms import AdminPasswordChangeForm
from django.utils.translation import gettext_lazy as _

Person = get_user_model()


class PersonPasswordChangeForm(AdminPasswordChangeForm):
    """
    This is the Django admin's form for setting somebody's password, except that this form saves
    the password field alone, by naming that field in update_fields. The history of people leaves
    the password out, so TrackedChangeHistoricalRecords can tell from update_fields alone, without
    reading the database, that the save has nothing to record.
    """

    def save(self, commit: bool = True):
        person = super().save(commit=False)
        if commit:
            person.save(update_fields=["password"])
        return person


class SignupForm(forms.ModelForm):
    password = forms.CharField(
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
        min_length=8,
    )
    password_confirm = forms.CharField(
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
        label=_("Confirm password"),
    )

    class Meta:
        model = Person
        # Avoid having too many fields here, so that we don't push the OAuth methods too far down
        fields = ["email", "preferred_name", "last_name", "is_supporter"]
        labels = {"is_supporter": _("I am a supporter")}

    def clean(self):
        cleaned = super().clean()
        pw = cleaned.get("password")
        pw2 = cleaned.get("password_confirm")
        if pw and pw2 and pw != pw2:
            self.add_error("password_confirm", "Passwords do not match.")
        return cleaned

    def save(self, commit=True):
        person = super().save(commit=False)
        person.set_password(self.cleaned_data["password"])
        if commit:
            person.save()
        return person


class LoginForm(forms.Form):
    email = forms.EmailField(widget=forms.EmailInput(attrs={"autocomplete": "email"}))
    password = forms.CharField(
        widget=forms.PasswordInput(attrs={"autocomplete": "current-password"})
    )

    def __init__(self, request=None, *args, **kwargs):
        self.request = request
        self._person = None
        super().__init__(*args, **kwargs)

    def clean(self):
        cleaned = super().clean()
        email = cleaned.get("email")
        password = cleaned.get("password")
        if email and password:
            self._person = authenticate(self.request, username=email, password=password)
            if self._person is None:
                raise forms.ValidationError(_("Invalid email address or password."))
            if not self._person.is_active:
                raise forms.ValidationError(_("This account has been deactivated."))
        return cleaned

    def get_person(self):
        return self._person
