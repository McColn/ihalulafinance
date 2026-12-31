import logging
import os

from django import forms
from django.utils import timezone
from django.utils.translation import gettext, gettext_lazy

from employees.models import TONES, Department, Employee

from .models import KINDS, Confidentiality, Document, Folder, Want

log = logging.getLogger(__name__)

MAX_SIZE = 25 * 1024 * 1024
ALLOWED = tuple(KINDS)  # .pdf, images, Word, Excel, PowerPoint
PREVIEWABLE = (".pdf", ".png", ".jpg", ".jpeg")


def check_upload(upload, confidential):
    if not upload:
        return upload
    ext = os.path.splitext(upload.name)[1].lower()
    if ext not in ALLOWED:
        raise forms.ValidationError(gettext("Upload a PDF, image, Word, Excel or PowerPoint file."))
    if upload.size > MAX_SIZE:
        raise forms.ValidationError(gettext("The file must be smaller than 25 MB."))
    if confidential and ext not in PREVIEWABLE:
        raise forms.ValidationError(gettext("A confidential document must be a PDF or an image, so it can be shown watermarked inside the app. Save it as PDF first."))
    if ext == ".pdf":
        try:
            import pymupdf
        except ImportError:  # the server's fault, not the file's
            log.error("PyMuPDF is not installed: PDFs cannot be uploaded. Run: pip install -r requirements.txt")
            raise forms.ValidationError(gettext("PDF uploads are not set up on the server. Ask your administrator."))
        try:
            data = upload.read()
            upload.seek(0)
            with pymupdf.open(stream=data, filetype="pdf") as pdf:
                if pdf.page_count < 1:
                    raise ValueError
                if pdf.needs_pass:
                    raise forms.ValidationError(gettext("This PDF is password-protected. Upload it without a password."))
        except forms.ValidationError:
            raise
        except Exception:
            raise forms.ValidationError(gettext("This PDF could not be read. Check the file and try again."))
    elif ext in (".png", ".jpg", ".jpeg"):
        from PIL import Image
        try:
            with Image.open(upload) as img:
                img.verify()
        except Exception:
            raise forms.ValidationError(gettext("This image could not be read. Check the file and try again."))
        finally:
            upload.seek(0)
    return upload


class FolderChoiceField(forms.ModelChoiceField):
    """Folders listed as an indented tree."""

    def set_tree(self, tree, empty=None):
        self.queryset = Folder.objects.filter(pk__in=[f.pk for f, _ in tree])
        choices = [("", empty)] if empty else []
        for f, depth in tree:
            choices.append((f.pk, ("    " * depth) + ("└ " if depth else "") + f.name))
        self.choices = choices


class UploadForm(forms.ModelForm):
    """A file goes into the folder the person is in when they upload it; from the library page they
    choose the folder. New files are non-confidential and get their reference automatically."""

    upload = forms.FileField(label=gettext_lazy("File"),
                             help_text=gettext_lazy("PDF, image, Word, Excel or PowerPoint · up to 25 MB."))
    folder = FolderChoiceField(queryset=Folder.objects.none(), label=gettext_lazy("Folder"),
                               error_messages={"required": gettext_lazy("Choose the folder to upload to.")})

    class Meta:
        model = Document
        fields = ["title", "category", "description"]
        widgets = {
            "title": forms.TextInput(attrs={"placeholder": gettext_lazy("e.g. Staff leave policy 2027")}),
            "description": forms.Textarea(attrs={"rows": 3, "placeholder": gettext_lazy("What the file is about (optional).")}),
        }

    def __init__(self, *args, folder=None, folders=None, **kwargs):
        from .services import folder_tree
        super().__init__(*args, **kwargs)
        self.fields["folder"].set_tree(folder_tree(folders), empty=gettext("Choose a folder…"))
        self.fields["description"].label = gettext("Summary")
        self.fields["title"].required = False
        self.fields["title"].help_text = gettext("Leave empty to use the file name.")
        # The folder being viewed; without one the person chooses.
        self.destination = folder
        if not self.is_bound and folder is not None:
            self.initial["folder"] = folder.pk

    def clean(self):
        cleaned = super().clean()
        upload = cleaned.get("upload")
        if upload:
            try:
                check_upload(upload, False)
            except forms.ValidationError as error:
                self.add_error("upload", error)
            if not cleaned.get("title"):
                cleaned["title"] = os.path.splitext(os.path.basename(upload.name))[0][:200]
        return cleaned

    def save(self, commit=True):
        doc = super().save(commit=False)
        upload = self.cleaned_data["upload"]
        doc.title = self.cleaned_data["title"]
        doc.file = upload
        doc.original_name = os.path.basename(upload.name)[:200]
        doc.size = upload.size
        doc.confidentiality = Confidentiality.GENERAL
        doc.folder = self.cleaned_data["folder"]
        if commit:
            doc.save()
        return doc


class FolderForm(forms.ModelForm):
    parent = FolderChoiceField(queryset=Folder.objects.all(), required=False, label=gettext_lazy("Inside"))

    class Meta:
        model = Folder
        fields = ["name", "parent", "description", "color"]
        widgets = {
            "name": forms.TextInput(attrs={"placeholder": gettext_lazy("e.g. Contracts")}),
            "description": forms.TextInput(attrs={"placeholder": gettext_lazy("What is kept here (optional)")}),
            "color": forms.RadioSelect,
        }

    def __init__(self, *args, **kwargs):
        from .services import descendant_ids, folder_tree
        super().__init__(*args, **kwargs)
        folders = list(Folder.objects.all())
        tree = folder_tree(folders)
        if self.instance.pk:  # a folder cannot go inside itself or its own subfolders
            banned = descendant_ids(self.instance, folders) | {self.instance.pk}
            tree = [(f, d) for f, d in tree if f.pk not in banned]
        self.fields["parent"].set_tree(tree, empty=gettext("Top level"))
        self.fields["color"].choices = TONES

    def clean_name(self):
        return " ".join(self.cleaned_data["name"].split())

    def clean(self):
        cleaned = super().clean()
        name, parent = cleaned.get("name"), cleaned.get("parent")
        if name:
            clash = Folder.objects.filter(parent=parent, name__iexact=name).exclude(pk=self.instance.pk)
            if clash.exists():
                self.add_error("name", gettext("There is already a folder with this name here."))
        return cleaned


class MoveForm(forms.Form):
    folder = FolderChoiceField(queryset=Folder.objects.none(), label=gettext_lazy("Move to"))

    def __init__(self, *args, **kwargs):
        from .services import folder_tree
        super().__init__(*args, **kwargs)
        self.fields["folder"].set_tree(folder_tree(), empty=gettext("Choose a folder…"))


class AccessRequestForm(forms.Form):
    wants = forms.ChoiceField(label=gettext_lazy("What do you need?"), widget=forms.RadioSelect)
    reason = forms.CharField(label=gettext_lazy("Why you need it"), widget=forms.Textarea(attrs={
        "rows": 3, "placeholder": gettext_lazy("e.g. I am preparing the Q1 procurement plan and need the current procedure.")}))

    def __init__(self, *args, missing="both", confidential=False, **kwargs):
        super().__init__(*args, **kwargs)
        # Only offer what the person does not have yet (confidential files never download).
        if confidential:
            offer = [Want.OPEN]
        else:
            offer = {"both": [Want.OPEN, Want.DOWNLOAD, Want.BOTH], "open": [Want.OPEN],
                     "download": [Want.DOWNLOAD]}.get(missing, [])
        choices = [(w.value, w.label) for w in offer]
        self.fields["wants"].choices = choices
        if choices and not self.is_bound:
            self.initial["wants"] = Want.OPEN if missing == "both" else choices[0][0]


class ApproveAccessForm(forms.Form):
    grant = forms.ChoiceField(label=gettext_lazy("Allow"), widget=forms.RadioSelect)
    expires_on = forms.DateField(label=gettext_lazy("Access until"), required=False,
                                 widget=forms.DateInput(attrs={"type": "date"}),
                                 help_text=gettext_lazy("Leave empty for no end date."))
    note = forms.CharField(label=gettext_lazy("Note"), required=False, widget=forms.Textarea(attrs={
        "rows": 2, "placeholder": gettext_lazy("Optional, e.g. Approved for the audit period.")}))

    def __init__(self, *args, wants=None, confidential=False, **kwargs):
        super().__init__(*args, **kwargs)
        choices = [(Want.OPEN.value, gettext("Open only"))]
        if not confidential:
            choices += [(Want.DOWNLOAD.value, gettext("Download only")), (Want.BOTH.value, gettext("Open and download"))]
        self.fields["grant"].choices = choices
        if wants and not self.is_bound:
            self.initial["grant"] = wants if any(v == wants for v, _ in choices) else Want.OPEN

    def clean_expires_on(self):
        day = self.cleaned_data.get("expires_on")
        if day and day < timezone.localdate():
            raise forms.ValidationError(gettext("Choose today or a later date."))
        return day


class ShareForm(forms.Form):
    """Give people and/or departments access to a file or folder, without a request."""
    departments = forms.ModelMultipleChoiceField(queryset=Department.objects.none(), required=False,
                                                 label=gettext_lazy("Departments"),
                                                 widget=forms.CheckboxSelectMultiple)
    people = forms.ModelMultipleChoiceField(queryset=Employee.objects.none(), required=False,
                                            label=gettext_lazy("People"), widget=forms.CheckboxSelectMultiple)
    grant = forms.ChoiceField(label=gettext_lazy("What may they do?"), widget=forms.RadioSelect, initial=Want.OPEN)
    expires_on = forms.DateField(label=gettext_lazy("Access until"), required=False,
                                 widget=forms.DateInput(attrs={"type": "date"}),
                                 help_text=gettext_lazy("Leave empty for no end date."))

    def __init__(self, *args, user, confidential=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["departments"].queryset = Department.objects.all()
        self.fields["people"].queryset = (Employee.objects.filter(is_active=True).exclude(pk=user.pk)
                                          .select_related("department"))
        choices = [(Want.OPEN.value, Want.OPEN.label)]
        if not confidential:
            choices += [(Want.DOWNLOAD.value, Want.DOWNLOAD.label), (Want.BOTH.value, Want.BOTH.label)]
        self.fields["grant"].choices = choices

    def clean_expires_on(self):
        day = self.cleaned_data.get("expires_on")
        if day and day < timezone.localdate():
            raise forms.ValidationError(gettext("Choose today or a later date."))
        return day

    def clean(self):
        cleaned = super().clean()
        if not self.errors and not cleaned.get("people") and not cleaned.get("departments"):
            raise forms.ValidationError(gettext("Choose at least one person or department."))
        return cleaned


class ReasonForm(forms.Form):
    reason = forms.CharField(label=gettext_lazy("Reason"), widget=forms.Textarea(attrs={
        "rows": 3, "placeholder": gettext_lazy("Why is this request declined?")}))
