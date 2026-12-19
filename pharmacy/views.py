import csv
import json
import os
import tempfile
import uuid
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.decorators import login_required
from django.utils.http import url_has_allowed_host_and_scheme
from django.core.exceptions import ValidationError
from django.db.models import Q, Sum
from django.http import FileResponse, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from pharmacy.forms import (
    CustomerForm,
    LoginForm,
    MedicineForm,
    StoreSettingsForm,
    SupplierForm,
)
from pharmacy.models import (
    Batch,
    Customer,
    Medicine,
    PrescriptionLog,
    PurchaseBill,
    PurchaseItem,
    SalesInvoice,
    SalesItem,
    StoreSettings,
    Supplier,
)
from pharmacy.services.amount_words import amount_in_words
from pharmacy.services.billing import cancel_invoice, create_sales_invoice
from pharmacy.services.data_transfer import (
    SECTIONS as BACKUP_SECTIONS,
    export_all,
    restore_all,
    sqlite_backup_to,
    validate_backup,
)
from pharmacy.services.master_import import (
    MASTER_FIELDS,
    apply_master_import,
    export_master,
    parse_master_file,
    preview_master_import,
)
from pharmacy.services.purchase import create_purchase_bill


def login_view(request):
    if request.user.is_authenticated:
        return redirect("dashboard")
    form = LoginForm(request.POST or None)
    error = ""
    if request.method == "POST" and form.is_valid():
        user = authenticate(
            request,
            username=form.cleaned_data["username"],
            password=form.cleaned_data["password"],
        )
        if user:
            login(request, user)
            next_url = request.GET.get("next", "")
            if next_url and url_has_allowed_host_and_scheme(
                next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
            ):
                return redirect(next_url)
            return redirect("dashboard")
        error = "The username or password was not recognized."
    return render(request, "pharmacy/login.html", {"form": form, "error": error})


@login_required
def logout_view(request):
    logout(request)
    return redirect("login")


@login_required
def dashboard(request):
    today = timezone.localdate()
    medicines = Medicine.objects.filter(is_active=True)
    invoices = SalesInvoice.objects.filter(date=today, status="Final")
    stock = {medicine.pk: medicine.saleable_stock_units for medicine in medicines}
    low_stock_count = sum(
        1 for medicine in medicines if stock[medicine.pk] < medicine.reorder_level * medicine.pack_size
    )
    batches = Batch.objects.filter(qty_units__gt=0)
    expiry_count = batches.filter(expiry_date__gte=today, expiry_date__lte=today + timedelta(days=90)).count()
    expired_count = batches.filter(expiry_date__lt=today).count()
    return render(
        request,
        "pharmacy/dashboard.html",
        {
            "today": today,
            "today_sales": invoices.aggregate(total=Sum("grand_total"))["total"] or Decimal("0"),
            "today_count": invoices.count(),
            "low_stock_count": low_stock_count,
            "expiry_count": expiry_count,
            "expired_count": expired_count,
            "recent_invoices": SalesInvoice.objects.filter(status="Final")[:8],
            "store": StoreSettings.get_solo(),
        },
    )


@login_required
def billing_new(request):
    customers = Customer.objects.exclude(name__iexact="Walk-in Customer")
    if request.method == "POST":
        try:
            data = json.loads(request.POST.get("cart_json") or "{}")
            invoice = create_sales_invoice(data, request.user)
        except (json.JSONDecodeError, ValidationError) as error:
            if isinstance(error, ValidationError):
                error = "; ".join(error.messages)
            return render(
                request,
                "pharmacy/billing.html",
                {
                    "customers": customers,
                    "medicines": Medicine.objects.filter(is_active=True),
                    "cart_json": request.POST.get("cart_json", ""),
                    "error": str(error),
                    "store": StoreSettings.get_solo(),
                },
            )
        messages.success(request, f"Invoice {invoice.invoice_no} saved.")
        return redirect("invoice-print", pk=invoice.pk)
    return render(
        request,
        "pharmacy/billing.html",
        {
            "customers": customers,
            "medicines": Medicine.objects.filter(is_active=True),
            "store": StoreSettings.get_solo(),
        },
    )


@login_required
@require_GET
def medicine_search(request):
    query = request.GET.get("q", "").strip()
    medicines = Medicine.objects.filter(is_active=True)
    if query:
        medicines = medicines.filter(
            Q(name__icontains=query)
            | Q(salt_composition__icontains=query)
            | Q(barcode__icontains=query)
        )
    today = timezone.localdate()
    results = []
    for medicine in medicines[:20]:
        batches = list(
            medicine.batches.filter(qty_units__gt=0, expiry_date__gte=today).order_by("expiry_date")
        )
        results.append(
            {
                "id": medicine.pk,
                "name": medicine.name,
                "salt_composition": medicine.salt_composition,
                "manufacturer": medicine.manufacturer,
                "barcode": medicine.barcode or "",
                "hsn_code": medicine.hsn_code,
                "gst_rate": medicine.gst_rate,
                "schedule": medicine.schedule,
                "pack_size": medicine.pack_size,
                "mrp": str(medicine.mrp),
                "rack_location": medicine.rack_location,
                "stock_units": sum(batch.qty_units for batch in batches),
                "stock_strips": sum(batch.qty_units for batch in batches) // medicine.pack_size,
                "nearest_expiry": batches[0].expiry_date.isoformat() if batches else None,
                "batches": [
                    {
                        "id": batch.pk,
                        "batch_no": batch.batch_no,
                        "expiry_date": batch.expiry_date.isoformat(),
                        "mrp": str(batch.mrp),
                        "qty_units": batch.qty_units,
                        "qty_strips": batch.qty_units // medicine.pack_size,
                        "loose_units": batch.qty_units % medicine.pack_size,
                    }
                    for batch in batches
                ],
            }
        )
    return JsonResponse({"results": results})


@login_required
@require_GET
def medicine_substitutes(request, medicine_id):
    medicine = get_object_or_404(Medicine, pk=medicine_id)
    today = timezone.localdate()
    matches = Medicine.objects.filter(
        salt_composition__iexact=medicine.salt_composition,
        is_active=True,
    ).exclude(pk=medicine.pk)
    results = []
    for item in matches:
        stock_units = item.batches.filter(qty_units__gt=0, expiry_date__gte=today).aggregate(
            total=Sum("qty_units")
        )["total"] or 0
        if stock_units:
            results.append(
                {
                    "id": item.pk,
                    "name": item.name,
                    "mrp": str(item.mrp),
                    "schedule": item.schedule,
                    "stock_units": stock_units,
                    "stock_strips": stock_units // item.pack_size,
                }
            )
    return JsonResponse({"results": results})


@login_required
def invoice_print(request, pk):
    invoice = get_object_or_404(
        SalesInvoice.objects.prefetch_related("items__batch", "items__medicine"), pk=pk
    )
    slab_summary = {}
    for item in invoice.items.all():
        slab = slab_summary.setdefault(
            item.gst_rate,
            {
                "taxable": Decimal("0"),
                "cgst": Decimal("0"),
                "sgst": Decimal("0"),
                "igst": Decimal("0"),
            },
        )
        slab["taxable"] += item.taxable
        slab["cgst"] += item.cgst
        slab["sgst"] += item.sgst
        slab["igst"] += item.igst
    return render(
        request,
        "pharmacy/invoice_print.html",
        {
            "invoice": invoice,
            "store": StoreSettings.get_solo(),
            "slab_summary": slab_summary,
            "amount_words": amount_in_words(invoice.grand_total),
            "combined_gst": invoice.cgst + invoice.sgst,
        },
    )


@login_required
def invoices_list(request):
    invoices = SalesInvoice.objects.all()
    start, end = _date_range(request)
    if start:
        invoices = invoices.filter(date__gte=start)
    if end:
        invoices = invoices.filter(date__lte=end)
    query = request.GET.get("q", "").strip()
    if query:
        invoices = invoices.filter(
            Q(invoice_no__icontains=query)
            | Q(customer_name__icontains=query)
            | Q(patient_name__icontains=query)
        )
    return render(request, "pharmacy/invoices.html", {"invoices": invoices[:300], "start": start, "end": end})


@login_required
@require_POST
def invoice_cancel(request, pk):
    invoice = get_object_or_404(SalesInvoice, pk=pk)
    cancel_invoice(invoice)
    messages.success(request, f"Invoice {invoice.invoice_no} cancelled and stock restored.")
    return redirect("invoices")


@login_required
def purchases_list(request):
    bills = PurchaseBill.objects.select_related("supplier").all()[:300]
    return render(request, "pharmacy/purchases.html", {"bills": bills})


@login_required
def purchase_new(request):
    if request.method == "POST":
        try:
            data = json.loads(request.POST.get("purchase_json") or "{}")
            bill = create_purchase_bill(data, request.user)
        except (json.JSONDecodeError, ValidationError) as error:
            if isinstance(error, ValidationError):
                error = "; ".join(error.messages)
            return render(
                request,
                "pharmacy/purchase_new.html",
                {
                    "suppliers": Supplier.objects.all(),
                    "medicines": Medicine.objects.filter(is_active=True),
                    "purchase_json": request.POST.get("purchase_json", ""),
                    "error": str(error),
                },
            )
        messages.success(request, f"Purchase bill {bill.bill_no} saved.")
        return redirect("purchases")
    return render(
        request,
        "pharmacy/purchase_new.html",
        {
            "suppliers": Supplier.objects.all(),
            "medicines": Medicine.objects.filter(is_active=True),
        },
    )


@login_required
def medicines_list(request):
    query = request.GET.get("q", "").strip()
    medicines = Medicine.objects.all()
    if query:
        medicines = medicines.filter(
            Q(name__icontains=query) | Q(salt_composition__icontains=query) | Q(barcode__icontains=query)
        )
    return render(request, "pharmacy/medicines.html", {"medicines": medicines, "query": query})


@login_required
def medicine_edit(request, pk=None):
    medicine = get_object_or_404(Medicine, pk=pk) if pk else None
    form = MedicineForm(request.POST or None, instance=medicine)
    if request.method == "POST" and form.is_valid():
        saved = form.save()
        messages.success(request, f"{saved.name} saved.")
        return redirect("medicines")
    return render(request, "pharmacy/form_page.html", {"form": form, "title": "Medicine", "back_url": "medicines"})


@login_required
def suppliers_list(request):
    query = request.GET.get("q", "").strip()
    suppliers = Supplier.objects.all()
    if query:
        suppliers = suppliers.filter(
            Q(name__icontains=query) | Q(gstin__icontains=query) | Q(phone__icontains=query)
        )
    return render(
        request, "pharmacy/suppliers.html", {"suppliers": suppliers, "query": query}
    )


@login_required
def supplier_edit(request, pk=None):
    supplier = get_object_or_404(Supplier, pk=pk) if pk else None
    form = SupplierForm(request.POST or None, instance=supplier)
    if request.method == "POST" and form.is_valid():
        saved = form.save()
        messages.success(request, f"{saved.name} saved.")
        return redirect("suppliers")
    return render(request, "pharmacy/form_page.html", {"form": form, "title": "Supplier", "back_url": "suppliers"})


@login_required
def customers_list(request):
    query = request.GET.get("q", "").strip()
    customers = Customer.objects.all()
    if query:
        customers = customers.filter(
            Q(name__icontains=query)
            | Q(gstin__icontains=query)
            | Q(phone__icontains=query)
        )
    return render(
        request, "pharmacy/customers.html", {"customers": customers, "query": query}
    )


@login_required
def customer_edit(request, pk=None):
    customer = get_object_or_404(Customer, pk=pk) if pk else None
    form = CustomerForm(request.POST or None, instance=customer)
    if request.method == "POST" and form.is_valid():
        saved = form.save()
        messages.success(request, f"{saved.name} saved.")
        return redirect("customers")
    return render(request, "pharmacy/form_page.html", {"form": form, "title": "Customer", "back_url": "customers"})


@login_required
def settings_page(request):
    store = StoreSettings.get_solo()
    form = StoreSettingsForm(request.POST or None, instance=store)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Store settings saved.")
        return redirect("settings")
    return render(request, "pharmacy/form_page.html", {"form": form, "title": "Store settings", "back_url": "dashboard"})


BACKUP_LABELS = {
    "store_settings": "Store settings",
    "medicines": "Medicines",
    "suppliers": "Suppliers",
    "customers": "Customers",
    "batches": "Batches",
    "purchase_bills": "Purchase bills",
    "purchase_items": "Purchase items",
    "sales_invoices": "Sales invoices",
    "sales_items": "Sales items",
    "prescription_logs": "Prescription logs",
}


def _staff_required(request):
    if not request.user.is_staff:
        return HttpResponse("Staff access required.", status=403)


def _backup_context(**values):
    context = {
        "sections": [
            {
                "name": section,
                "label": BACKUP_LABELS[section],
                "current_count": model.objects.count(),
            }
            for section, model in BACKUP_SECTIONS.items()
        ]
    }
    context.update(values)
    return context


@login_required
def backup_page(request):
    denied = _staff_required(request)
    if denied:
        return denied
    return render(request, "pharmacy/backup.html", _backup_context())


@login_required
def backup_download(request):
    denied = _staff_required(request)
    if denied:
        return denied
    descriptor, backup_path = tempfile.mkstemp(suffix=".sqlite3")
    os.close(descriptor)
    try:
        sqlite_backup_to(backup_path)
    except Exception:
        os.unlink(backup_path)
        raise
    response = FileResponse(
        open(backup_path, "rb"),
        as_attachment=True,
        filename=f"mederp-backup-{timezone.localdate().isoformat()}.sqlite3",
        content_type="application/vnd.sqlite3",
    )
    response._resource_closers.append(lambda: os.unlink(backup_path))
    return response


@login_required
def backup_export_json(request):
    denied = _staff_required(request)
    if denied:
        return denied
    response = HttpResponse(
        json.dumps(export_all(), ensure_ascii=False, indent=2),
        content_type="application/json; charset=utf-8",
    )
    response["Content-Disposition"] = (
        f'attachment; filename="mederp-data-{timezone.localdate().isoformat()}.json"'
    )
    return response


def _import_path(token, suffix):
    return Path(settings.DATA_DIR) / "imports" / f"{token}.{suffix}"


def _clear_pending_import(request, key):
    token = request.session.pop(key, None)
    filename_key = f"{key}_filename"
    filename = request.session.pop(filename_key, None)
    if token:
        suffix = Path(filename or "upload.json").suffix.lstrip(".") or "json"
        _import_path(token, suffix).unlink(missing_ok=True)


def _render_backup(request, **values):
    return render(
        request,
        "pharmacy/backup.html",
        _backup_context(**values),
    )


@login_required
@require_POST
def backup_restore(request):
    denied = _staff_required(request)
    if denied:
        return denied
    if request.POST.get("step") == "check":
        _clear_pending_import(request, "restore_token")
        upload = request.FILES.get("backup_file")
        if not upload:
            return _render_backup(request, restore_errors=["Choose a JSON backup file."])
        if upload.size > 20 * 1024 * 1024:
            return _render_backup(request, restore_errors=["Backup files may not exceed 20 MB."])
        try:
            content = upload.read()
            payload = json.loads(content.decode("utf-8"))
        except UnicodeDecodeError:
            return _render_backup(
                request, restore_errors=["Backup file must be UTF-8 encoded JSON."]
            )
        except json.JSONDecodeError as error:
            return _render_backup(
                request, restore_errors=[f"Invalid JSON: {error.msg}."]
            )
        errors = validate_backup(payload)
        if errors:
            return _render_backup(request, restore_errors=errors)

        token = uuid.uuid4().hex
        import_dir = Path(settings.DATA_DIR) / "imports"
        import_dir.mkdir(parents=True, exist_ok=True)
        _import_path(token, "json").write_bytes(content)
        request.session["restore_token"] = token
        counts = {section: len(payload["data"][section]) for section in BACKUP_SECTIONS}
        sections = [
            {
                "name": section,
                "label": BACKUP_LABELS[section],
                "file_count": counts[section],
                "current_count": model.objects.count(),
            }
            for section, model in BACKUP_SECTIONS.items()
        ]
        return _render_backup(
            request,
            restore_sections=sections,
            restore_token=token,
        )

    if request.POST.get("step") != "confirm":
        return _render_backup(request, restore_errors=["Choose a valid restore step."])
    if request.POST.get("confirm_restore") != "yes":
        return _render_backup(
            request,
            restore_errors=["Confirm that all current data will be replaced before restoring."],
        )
    token = request.POST.get("token", "")
    if not token or token != request.session.get("restore_token"):
        return _render_backup(
            request, restore_errors=["Restore check is missing or expired. Upload the file again."]
        )
    backup_path = _import_path(token, "json")
    if not backup_path.is_file():
        _clear_pending_import(request, "restore_token")
        return _render_backup(
            request, restore_errors=["Restore file is missing or expired. Upload it again."]
        )
    try:
        payload = json.loads(backup_path.read_text(encoding="utf-8"))
        errors = validate_backup(payload)
        if errors:
            _clear_pending_import(request, "restore_token")
            return _render_backup(request, restore_errors=errors)
        safety_path = restore_all(payload)
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        _clear_pending_import(request, "restore_token")
        return _render_backup(request, restore_errors=[f"Restore file is invalid: {error}."])
    except ValidationError as error:
        _clear_pending_import(request, "restore_token")
        return _render_backup(request, restore_errors=error.messages)
    _clear_pending_import(request, "restore_token")
    messages.success(request, f"Data restored. Safety copy: {safety_path.name}")
    return redirect("backup")


@login_required
def master_export(request, kind):
    if kind not in MASTER_FIELDS:
        return HttpResponse("Unknown master-data type.", status=404)
    output_format = request.GET.get("format", "csv").casefold()
    document = export_master(kind)
    if output_format == "json":
        response = HttpResponse(
            json.dumps(document, ensure_ascii=False, indent=2),
            content_type="application/json; charset=utf-8",
        )
        response["Content-Disposition"] = f'attachment; filename="mederp-{kind}.json"'
        return response
    if output_format != "csv":
        return HttpResponse("Choose csv or json format.", status=400)
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="mederp-{kind}.csv"'
    response.write("\ufeff")
    writer = csv.writer(response)
    writer.writerow(MASTER_FIELDS[kind])
    for record in document["records"]:
        writer.writerow(
            [
                ("yes" if record[field] else "no")
                if field == "is_active"
                else record[field]
                for field in MASTER_FIELDS[kind]
            ]
        )
    return response


def _master_import_response(request, kind, **values):
    title = "Medicines" if kind == "medicines" else "Suppliers"
    list_url = "medicines" if kind == "medicines" else "suppliers"
    return render(
        request,
        "pharmacy/master_import.html",
        {
            "kind": kind,
            "title": title,
            "list_url": list_url,
            **values,
        },
    )


@login_required
def master_import(request, kind):
    if kind not in MASTER_FIELDS:
        return HttpResponse("Unknown master-data type.", status=404)
    session_key = f"master_import_{kind}"
    if request.method == "GET":
        return _master_import_response(request, kind)
    if request.POST.get("step") == "check":
        _clear_pending_import(request, session_key)
        upload = request.FILES.get("import_file")
        if not upload:
            return _master_import_response(request, kind, errors=["Choose a CSV or JSON file."])
        if upload.size > 5 * 1024 * 1024:
            return _master_import_response(
                request, kind, errors=["Import files may not exceed 5 MB."]
            )
        filename = Path(upload.name).name
        content = upload.read()
        try:
            raw_rows, warnings = parse_master_file(kind, filename, content)
            preview = preview_master_import(kind, raw_rows)
        except ValidationError as error:
            return _master_import_response(request, kind, errors=error.messages)
        has_errors = bool(preview["counts"]["error"])
        token = None
        if not has_errors:
            token = uuid.uuid4().hex
            import_dir = Path(settings.DATA_DIR) / "imports"
            import_dir.mkdir(parents=True, exist_ok=True)
            suffix = Path(filename).suffix.lstrip(".") or "upload"
            _import_path(token, suffix).write_bytes(content)
            request.session[session_key] = token
            request.session[f"{session_key}_filename"] = filename
        return _master_import_response(
            request,
            kind,
            preview=preview,
            warnings=warnings,
            token=token,
            has_errors=has_errors,
        )

    if request.POST.get("step") != "confirm":
        return _master_import_response(request, kind, errors=["Choose a valid import step."])
    if request.POST.get("confirm_import") != "yes":
        return _master_import_response(
            request, kind, errors=["Confirm the import before applying changes."]
        )
    token = request.POST.get("token", "")
    if not token or token != request.session.get(session_key):
        return _master_import_response(
            request, kind, errors=["Import preview is missing or expired. Upload the file again."]
        )
    filename = request.session.get(f"{session_key}_filename", "upload.csv")
    suffix = Path(filename).suffix.lstrip(".") or "upload"
    import_path = _import_path(token, suffix)
    if not import_path.is_file():
        _clear_pending_import(request, session_key)
        return _master_import_response(
            request, kind, errors=["Import file is missing or expired. Upload it again."]
        )
    try:
        raw_rows, warnings = parse_master_file(kind, filename, import_path.read_bytes())
        counts = apply_master_import(kind, raw_rows)
    except ValidationError as error:
        _clear_pending_import(request, session_key)
        return _master_import_response(request, kind, errors=error.messages)
    _clear_pending_import(request, session_key)
    messages.success(
        request,
        f"Import complete: {counts['add']} added, {counts['update']} updated, "
        f"{counts['unchanged']} unchanged.",
    )
    return redirect("medicines" if kind == "medicines" else "suppliers")


def _date_range(request):
    start = request.GET.get("from", "")
    end = request.GET.get("to", "")
    try:
        start = date.fromisoformat(start) if start else None
    except ValueError:
        start = None
    try:
        end = date.fromisoformat(end) if end else None
    except ValueError:
        end = None
    return start, end


def _csv_response(filename, header, rows):
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{filename}.csv"'
    response.write("\ufeff")
    writer = csv.writer(response)
    writer.writerow(header)
    writer.writerows(rows)
    return response


@login_required
def report(request, report_name):
    start, end = _date_range(request)
    invoices = SalesInvoice.objects.filter(status="Final")
    purchases = PurchaseBill.objects.all()
    if start:
        invoices = invoices.filter(date__gte=start)
        purchases = purchases.filter(bill_date__gte=start)
    if end:
        invoices = invoices.filter(date__lte=end)
        purchases = purchases.filter(bill_date__lte=end)
    context = {"report_name": report_name, "start": start, "end": end}

    if report_name == "sales":
        rows = list(invoices.select_related("customer"))
        context["rows"] = rows
        if request.GET.get("format") == "csv":
            return _csv_response(
                "sales-register",
                ["Invoice", "Date", "Customer", "Taxable", "CGST", "SGST", "IGST", "Grand Total"],
                [
                    [row.invoice_no, row.date, row.customer_name, row.taxable, row.cgst, row.sgst, row.igst, row.grand_total]
                    for row in rows
                ],
            )
    elif report_name == "purchases":
        rows = list(purchases.select_related("supplier"))
        context["rows"] = rows
        if request.GET.get("format") == "csv":
            return _csv_response(
                "purchase-register",
                ["Bill", "Date", "Supplier", "Taxable", "CGST", "SGST", "IGST", "Grand Total"],
                [
                    [row.bill_no, row.bill_date, row.supplier.name, row.taxable, row.cgst, row.sgst, row.igst, row.grand_total]
                    for row in rows
                ],
            )
    elif report_name == "gstr1":
        lines = SalesItem.objects.filter(invoice__in=invoices).select_related("invoice", "medicine")
        b2b = [row for row in invoices.select_related("customer") if row.customer and row.customer.gstin]
        b2c = {}
        hsn = {}
        for line in lines:
            if line.invoice.customer and line.invoice.customer.gstin:
                pass
            else:
                key = (line.gst_rate, line.invoice.customer.state if line.invoice.customer else "Maharashtra")
                slab = b2c.setdefault(key, {"taxable": Decimal("0"), "tax": Decimal("0")})
                slab["taxable"] += line.taxable
                slab["tax"] += line.cgst + line.sgst + line.igst
            key = (line.hsn_code, line.medicine.name, line.gst_rate)
            summary = hsn.setdefault(
                key,
                {"qty": Decimal("0"), "taxable": Decimal("0"), "tax": Decimal("0")},
            )
            summary["qty"] += line.qty_units
            summary["taxable"] += line.taxable
            summary["tax"] += line.cgst + line.sgst + line.igst
        context.update({"b2b": b2b, "b2c": b2c, "hsn": hsn})
        if request.GET.get("format") == "csv":
            return _csv_response(
                "gstr1",
                ["Section", "Invoice/HSN", "Date/Medicine", "Customer/Rate", "GSTIN/Place", "Qty Units", "Taxable", "CGST", "SGST", "IGST", "Tax/Total"],
                [
                    *[
                        [
                            "B2B",
                            row.invoice_no,
                            row.date,
                            row.customer_name,
                            row.customer.gstin,
                            "",
                            row.taxable,
                            row.cgst,
                            row.sgst,
                            row.igst,
                            row.grand_total,
                        ]
                        for row in b2b
                    ],
                    *[
                        ["B2C", "", "", key[0], key[1], "", value["taxable"], "", "", "", value["tax"]]
                        for key, value in b2c.items()
                    ],
                    *[
                        ["HSN", key[0], key[1], key[2], "", value["qty"], value["taxable"], "", "", "", value["tax"]]
                        for key, value in hsn.items()
                    ],
                ],
            )
    elif report_name == "gstr3b":
        context["outward"] = invoices.aggregate(
            taxable=Sum("taxable"), cgst=Sum("cgst"), sgst=Sum("sgst"), igst=Sum("igst")
        )
        context["input_tax"] = purchases.aggregate(
            taxable=Sum("taxable"), cgst=Sum("cgst"), sgst=Sum("sgst"), igst=Sum("igst")
        )
        if request.GET.get("format") == "csv":
            outward = context["outward"]
            input_tax = context["input_tax"]
            return _csv_response(
                "gstr3b-summary",
                ["Category", "Taxable", "CGST", "SGST", "IGST"],
                [
                    ["Outward", outward["taxable"], outward["cgst"], outward["sgst"], outward["igst"]],
                    ["Input tax credit", input_tax["taxable"], input_tax["cgst"], input_tax["sgst"], input_tax["igst"]],
                ],
            )
    elif report_name == "stock":
        rows = []
        for batch in Batch.objects.select_related("medicine").filter(qty_units__gt=0):
            batch.stock_value = (
                batch.purchase_rate * batch.qty_units / batch.medicine.pack_size
            )
            rows.append(batch)
        context["rows"] = rows
        if request.GET.get("format") == "csv":
            return _csv_response(
                "stock-report",
                ["Medicine", "Batch", "Expiry", "Qty Units", "Purchase Rate", "Value"],
                [
                    [row.medicine.name, row.batch_no, row.expiry_date, row.qty_units, row.purchase_rate, row.stock_value]
                    for row in rows
                ],
            )
    elif report_name == "expiry":
        days = int(request.GET.get("days", "90")) if request.GET.get("days", "90").isdigit() else 90
        today = timezone.localdate()
        batches = Batch.objects.select_related("medicine").filter(qty_units__gt=0)
        rows = [
            batch
            for batch in batches
            if batch.expiry_date < today or batch.expiry_date <= today + timedelta(days=days)
        ]
        for batch in rows:
            batch.days_left = (batch.expiry_date - today).days
            batch.expiry_band = (
                "expired"
                if batch.days_left < 0
                else "soon"
                if batch.days_left <= 30
                else "watch"
                if batch.days_left <= 90
                else "in-date"
            )
        context.update({"rows": rows, "days": days, "today": today})
        if request.GET.get("format") == "csv":
            return _csv_response(
                "expiry-report",
                ["Medicine", "Batch", "Expiry", "Days Left", "Qty Units"],
                [[row.medicine.name, row.batch_no, row.expiry_date, row.days_left, row.qty_units] for row in rows],
            )
    elif report_name == "low-stock":
        rows = [
            medicine
            for medicine in Medicine.objects.filter(is_active=True)
            if medicine.saleable_stock_units < medicine.reorder_level * medicine.pack_size
        ]
        context["rows"] = rows
        if request.GET.get("format") == "csv":
            return _csv_response(
                "low-stock",
                ["Medicine", "Stock Units", "Stock Strips", "Reorder Strips"],
                [[row.name, row.saleable_stock_units, row.saleable_stock_units // row.pack_size, row.reorder_level] for row in rows],
            )
    elif report_name == "schedule-h":
        logs = PrescriptionLog.objects.select_related("invoice", "medicine", "batch").filter(
            invoice__status="Final"
        )
        if start:
            logs = logs.filter(date__gte=start)
        if end:
            logs = logs.filter(date__lte=end)
        context["rows"] = logs
        if request.GET.get("format") == "csv":
            return _csv_response(
                "schedule-h-register",
                ["Date", "Invoice", "Schedule", "Patient", "Doctor", "Medicine", "Batch", "Qty Units"],
                [[row.date, row.invoice.invoice_no, row.schedule, row.patient_name, row.doctor_name, row.medicine.name, row.batch.batch_no, row.qty_units] for row in logs],
            )
    else:
        return HttpResponse("Report not found.", status=404)
    return render(request, "pharmacy/report.html", context)
