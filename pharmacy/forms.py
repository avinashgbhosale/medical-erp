from django import forms
from django.core.exceptions import ValidationError

from pharmacy.models import Customer, Medicine, StoreSettings, Supplier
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
