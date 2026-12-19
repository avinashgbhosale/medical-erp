from django import forms
from django.contrib.auth import get_user_model, password_validation
from django.core.exceptions import ValidationError
from django.db.models import Q

from pharmacy.models import Customer, Medicine, StoreSettings, Supplier
from pharmacy.roles import OWNER, ROLES, user_role
from pharmacy.validators import validate_gstin


class StyledModelForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            if isinstance(field.widget, forms.CheckboxInput):
                field.widget.attrs.setdefault("class", "check-input")
            else:
                field.widget.attrs.setdefault("class", "form-control")


class MedicineForm(StyledModelForm):
    class Meta:
        model = Medicine
        fields = [
            "name",
            "salt_composition",
            "manufacturer",
            "hsn_code",
            "gst_rate",
            "schedule",
            "pack_size",
            "rack_location",
            "mrp",
            "barcode",
            "reorder_level",
            "is_active",
        ]


class SupplierForm(StyledModelForm):
    class Meta:
        model = Supplier
        fields = ["name", "gstin", "phone", "address", "state", "drug_license_no"]
        widgets = {"address": forms.Textarea(attrs={"rows": 3})}

    def clean(self):
        cleaned_data = super().clean()
        gstin = cleaned_data.get("gstin")
        if gstin:
            try:
                validate_gstin(gstin, cleaned_data.get("state"))
            except ValidationError as error:
                self.add_error("gstin", error)
        return cleaned_data


class CustomerForm(StyledModelForm):
    class Meta:
        model = Customer
        fields = ["name", "phone", "gstin", "address", "state"]
        widgets = {"address": forms.Textarea(attrs={"rows": 3})}

    def clean(self):
        cleaned_data = super().clean()
        gstin = cleaned_data.get("gstin")
        if gstin:
            try:
                validate_gstin(gstin, cleaned_data.get("state"))
            except ValidationError as error:
                self.add_error("gstin", error)
        return cleaned_data


class StoreSettingsForm(StyledModelForm):
    class Meta:
        model = StoreSettings
        fields = ["name", "address", "phone", "gstin", "drug_license_no", "state", "invoice_prefix"]
        widgets = {"address": forms.Textarea(attrs={"rows": 3})}

    def clean(self):
        cleaned_data = super().clean()
        gstin = cleaned_data.get("gstin")
        if gstin:
            try:
                validate_gstin(gstin, cleaned_data.get("state"))
            except ValidationError as error:
                self.add_error("gstin", error)
        return cleaned_data


class LoginForm(forms.Form):
    username = forms.CharField(widget=forms.TextInput(attrs={"autofocus": True}))
    password = forms.CharField(widget=forms.PasswordInput)


class UserForm(forms.Form):
    username = forms.CharField(max_length=150)
    first_name = forms.CharField(max_length=150, required=False)
    last_name = forms.CharField(max_length=150, required=False)
    role = forms.ChoiceField(choices=[("", "Choose a role"), *((role, role) for role in ROLES)])
    active = forms.BooleanField(required=False, initial=True)
    password = forms.CharField(
        required=False,
        label="Set new password",
        widget=forms.PasswordInput(render_value=False),
    )

    def __init__(self, *args, instance=None, request_user=None, **kwargs):
        self.instance = instance
        self.request_user = request_user
        initial = kwargs.pop("initial", {})
        if instance is not None:
            initial = {
                **initial,
                "username": instance.get_username(),
                "first_name": instance.first_name,
                "last_name": instance.last_name,
                "role": user_role(instance) or "",
                "active": instance.is_active,
            }
        super().__init__(*args, initial=initial, **kwargs)
        for field in self.fields.values():
            css_class = "check-input" if isinstance(field.widget, forms.CheckboxInput) else "form-control"
            field.widget.attrs.setdefault("class", css_class)
        if instance is None:
            self.fields["password"].required = True
            self.fields["password"].label = "Password"

    def clean_username(self):
        username = self.cleaned_data["username"].strip()
        users = get_user_model()._default_manager.filter(username__iexact=username)
        if self.instance is not None:
            users = users.exclude(pk=self.instance.pk)
        if users.exists():
            raise ValidationError("A user with this username already exists.")
        return username

    def clean(self):
        cleaned_data = super().clean()
        role = cleaned_data.get("role")
        active = cleaned_data.get("active", False)
        if self.instance is not None:
            if self.instance.is_superuser and role != OWNER:
                self.add_error("role", "Superusers must remain Owners.")
            if self.request_user and self.instance.pk == self.request_user.pk:
                if not active:
                    self.add_error("active", "You cannot deactivate your own account.")
                if role != user_role(self.instance):
                    self.add_error("role", "You cannot change your own role.")

        if "password" in cleaned_data and cleaned_data["password"]:
            target = get_user_model()(
                username=cleaned_data.get("username", ""),
                first_name=cleaned_data.get("first_name", ""),
                last_name=cleaned_data.get("last_name", ""),
            )
            try:
                password_validation.validate_password(cleaned_data["password"], user=target)
            except ValidationError as error:
                self.add_error("password", error)

        if self.instance is None and not (cleaned_data.get("password") or ""):
            self.add_error("password", "Enter a password for the new user.")

        owners = get_user_model()._default_manager.filter(is_active=True).filter(
            Q(is_superuser=True) | Q(groups__name=OWNER)
        ).distinct()
        if self.instance is not None:
            owners = owners.exclude(pk=self.instance.pk)
        would_be_owner = bool(active and (role == OWNER or (
            self.instance is not None and self.instance.is_superuser
        )))
        if owners.count() + int(would_be_owner) == 0:
            self.add_error("role", "The system must have at least one active Owner.")
        return cleaned_data
