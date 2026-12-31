"""Signatures and the company stamp: drawn on screen or uploaded, cleaned to a
transparent PNG and kept in private storage (never reachable by a public URL)."""
import base64
import binascii
import uuid
from io import BytesIO

from django import forms
from django.core.files.base import ContentFile
from django.http import FileResponse, Http404
from django.utils.translation import gettext, gettext_lazy
from PIL import Image, ImageChops, ImageOps

MAX_BYTES = 3 * 1024 * 1024
MAX_PIXELS = 30_000_000
SIGNATURE_SIZE = (600, 240)
STAMP_SIZE = (500, 500)


def signature_path(instance, filename):
    return f"signatures/{uuid.uuid4().hex}.png"


def stamp_path(instance, filename):
    return f"stamps/{uuid.uuid4().hex}.png"


def clean_image(source, size):
    """PNG bytes with the white (or grey photographed) paper made transparent and
    the empty border cut off."""
    try:
        image = Image.open(source)
        if image.width * image.height > MAX_PIXELS:
            raise forms.ValidationError(gettext("The picture is too large."))
        image = ImageOps.exif_transpose(image).convert("RGBA")
    except forms.ValidationError:
        raise
    except Exception:
        raise forms.ValidationError(gettext("Upload a PNG or JPG picture."))
    image.thumbnail((1600, 1600))
    flat = Image.new("RGBA", image.size, "white")
    flat.alpha_composite(image)
    grey = flat.convert("L")
    # The paper is the brightest common shade; anything close to it disappears.
    histogram, seen, paper = grey.histogram(), 0, 255
    for level in range(255, -1, -1):
        seen += histogram[level]
        if seen >= grey.width * grey.height * 0.3:
            paper = level
            break
    cut = max(90, int(paper * 0.82))
    alpha = grey.point(lambda v: 0 if v >= cut else min(255, int((cut - v) * 255 / (cut * 0.35))))
    flat.putalpha(ImageChops.multiply(alpha, flat.getchannel("A")))
    box = flat.getchannel("A").point(lambda v: 255 if v > 40 else 0).getbbox()
    if not box or box[2] - box[0] < 10 or box[3] - box[1] < 5:
        raise forms.ValidationError(gettext("The picture looks blank. Sign clearly in dark ink on white paper."))
    flat = flat.crop(box)
    flat.thumbnail(size)
    out = BytesIO()
    flat.save(out, "PNG", optimize=True)
    return out.getvalue()


class SignatureFields(forms.Form):
    """Mix into a form: draw (signature_data) or attach (signature_file)."""
    signature_data = forms.CharField(required=False, widget=forms.HiddenInput, max_length=MAX_BYTES)
    signature_file = forms.FileField(label=gettext_lazy("Attach a picture of the signature"), required=False,
                                     widget=forms.FileInput(attrs={"accept": "image/png,image/jpeg"}))
    remove_signature = forms.BooleanField(label=gettext_lazy("Remove signature"), required=False)

    def clean_signature(self, cleaned):
        """Sets self.signature_png; call from clean()."""
        self.signature_png = None
        upload, data = cleaned.get("signature_file"), cleaned.get("signature_data")
        try:
            if upload:
                if upload.size > MAX_BYTES:
                    raise forms.ValidationError(gettext("The picture must be smaller than 3 MB."))
                self.signature_png = clean_image(upload, SIGNATURE_SIZE)
            elif data:
                prefix = "data:image/png;base64,"
                if not data.startswith(prefix):
                    raise forms.ValidationError(gettext("The drawn signature could not be read."))
                try:
                    raw = base64.b64decode(data[len(prefix):], validate=True)
                except (binascii.Error, ValueError):
                    raise forms.ValidationError(gettext("The drawn signature could not be read."))
                self.signature_png = clean_image(BytesIO(raw), SIGNATURE_SIZE)
        except forms.ValidationError as error:
            self.add_error("signature_file", error)

    def apply_signature(self, person):
        if self.signature_png:
            replace_image(person, "signature", self.signature_png)
        elif self.cleaned_data.get("remove_signature") and person.signature:
            person.signature.delete(save=False)
            person.save(update_fields=["signature"])


class SignatureForm(SignatureFields):
    def clean(self):
        cleaned = super().clean()
        self.clean_signature(cleaned)
        if not self.errors and not self.signature_png and not cleaned.get("remove_signature"):
            raise forms.ValidationError(gettext("Draw your signature or attach a picture of it first."))
        return cleaned


def replace_image(instance, field, png):
    current = getattr(instance, field)
    if current:
        current.delete(save=False)
    current = getattr(instance, field)
    current.save("image.png", ContentFile(png), save=False)
    instance.save(update_fields=[field])


def serve_png(file):
    if not file:
        raise Http404
    try:
        response = FileResponse(file.open("rb"), content_type="image/png")
    except FileNotFoundError:
        raise Http404
    response["Cache-Control"] = "private, no-store"
    return response
