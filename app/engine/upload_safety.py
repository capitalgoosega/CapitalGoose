"""
Checks and cleans every uploaded document before it is stored and handed to a bank.

PDFs are opened and re-saved, so we only ever store a file that actually parses, and anything
that can run or hide inside a PDF is removed first: JavaScript, actions that run when the file
opens or a field changes, launch and import actions, embedded or attached files, XFA forms and
rich media. The pages, text, images and filled-in form values stay as they were.

Images (PNG, JPEG) are opened and re-saved from their pixels, which drops any hidden data
(location metadata, extra bytes appended to the file) and applies the camera's rotation.

Files we can't open, and PDFs that need a password to open, are refused with a message that
tells the person what to do instead. There is no virus scanner here: cleaning removes the
ways a PDF or image can act on its own, which is what a scanner mostly catches in these types.
"""
import io
import logging

log = logging.getLogger(__name__)

MAX_PDF_PAGES = 500
MAX_IMAGE_PIXELS = 60_000_000        # ~60 MP, well above any phone photo or scan

RESAVE_HELP = ("Please open it and save or print it to a new PDF, then upload that file. "
               "A photo of the page (JPEG or PNG) also works.")


class UploadRejected(ValueError):
    pass


# Keys removed from every dictionary in a PDF: things that run, hold other files, or replace the form.
_STRIP_KEYS = {"/JS", "/JavaScript", "/AA", "/OpenAction", "/EmbeddedFiles", "/EF", "/XFA",
               "/RichMediaContent", "/RichMediaSettings"}
# Actions that do more than move around the document or open a web link.
_BAD_ACTIONS = {"/JavaScript", "/Launch", "/ImportData", "/SubmitForm", "/GoToE", "/GoToR",
                "/RichMediaExecute", "/Rendition", "/Sound", "/Movie", "/Hide", "/SetOCGState", "/Trans"}
_BAD_ANNOTS = {"/FileAttachment", "/RichMedia", "/Movie", "/Sound", "/Screen", "/3D"}


def clean_pdf(data: bytes):
    """Returns (clean_bytes, removed) where removed lists what was taken out."""
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import ArrayObject, DictionaryObject, IndirectObject, NameObject

    try:
        reader = PdfReader(io.BytesIO(data), strict=False)
        if reader.is_encrypted:
            try:
                ok = reader.decrypt("")
            except Exception:
                ok = 0
            if not ok:
                raise UploadRejected("This PDF is password-protected, so the bank couldn't open it. "
                                     "Please remove the password, or print it to a new PDF, and upload that file.")
        pages = len(reader.pages)
    except UploadRejected:
        raise
    except Exception as e:
        log.info("upload: unreadable PDF (%s)", type(e).__name__)
        raise UploadRejected("We couldn't open this PDF. " + RESAVE_HELP)
    if pages < 1:
        raise UploadRejected("This PDF has no pages. " + RESAVE_HELP)
    if pages > MAX_PDF_PAGES:
        raise UploadRejected(f"This PDF has more than {MAX_PDF_PAGES} pages. Please upload only the pages asked for.")

    removed = set()
    try:
        writer = PdfWriter(clone_from=reader)

        def resolve(o):
            return o.get_object() if isinstance(o, IndirectObject) else o

        def scrub(d):
            for k in list(d.keys()):
                if k in _STRIP_KEYS:
                    removed.add(k.lstrip("/"))
                    del d[k]
            a = d.get("/A")
            if a is not None:
                act = resolve(a)
                if isinstance(act, DictionaryObject) and act.get("/S") in _BAD_ACTIONS:
                    removed.add(str(act.get("/S")).lstrip("/"))
                    del d["/A"]
            if d.get("/S") in _BAD_ACTIONS and "/Type" in d and d.get("/Type") == "/Action":
                removed.add(str(d.get("/S")).lstrip("/"))
                d[NameObject("/S")] = NameObject("/GoTo")   # inert: goes nowhere
                for k in list(d.keys()):
                    if k not in ("/Type", "/S"):
                        del d[k]
            nxt = d.get("/Next")
            if nxt is not None:
                removed.add("Next")
                del d["/Next"]

        def walk(o, depth=0):
            # Direct (nested) dictionaries and arrays; linked objects are covered by the loop below.
            if depth > 60:
                return
            if isinstance(o, DictionaryObject):
                scrub(o)
                for v in list(o.values()):
                    if not isinstance(v, IndirectObject):
                        walk(v, depth + 1)
            elif isinstance(o, ArrayObject):
                for v in o:
                    if not isinstance(v, IndirectObject):
                        walk(v, depth + 1)

        # Every object in the file, so nothing inside compressed object streams is missed.
        for obj in list(writer._objects):
            if obj is None:
                continue
            walk(obj.get_object() if hasattr(obj, "get_object") else obj)
        walk(writer._root_object)

        # Attachments, media and 3D annotations come off each page entirely.
        for page in writer.pages:
            annots = page.get("/Annots")
            if annots is None:
                continue
            arr = resolve(annots)
            if not isinstance(arr, ArrayObject):
                continue
            keep = ArrayObject()
            for a in arr:
                ad = resolve(a)
                if isinstance(ad, DictionaryObject) and ad.get("/Subtype") in _BAD_ANNOTS:
                    removed.add(str(ad.get("/Subtype")).lstrip("/"))
                    continue
                keep.append(a)
            page[NameObject("/Annots")] = keep

        # Drop everything no longer linked from the document (the removed scripts and files).
        try:
            writer.compress_identical_objects(remove_duplicates=False, remove_unreferenced=True)
        except TypeError:   # older pypdf names
            writer.compress_identical_objects(remove_identicals=False, remove_orphans=True)
        out = io.BytesIO()
        writer.write(out)
        clean = out.getvalue()
        if len(PdfReader(io.BytesIO(clean), strict=False).pages) != pages:
            raise ValueError("page count changed")
    except UploadRejected:
        raise
    except Exception as e:
        log.info("upload: PDF could not be re-saved (%s)", type(e).__name__)
        raise UploadRejected("We couldn't process this PDF. " + RESAVE_HELP)
    if removed:
        log.info("upload: removed from PDF: %s", ", ".join(sorted(removed)))
    return clean, sorted(removed)


def clean_image(data: bytes, content_type: str):
    from PIL import Image, ImageOps

    Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS     # larger raises DecompressionBombError
    try:
        with Image.open(io.BytesIO(data)) as probe:
            probe.verify()
        img = Image.open(io.BytesIO(data))
        if img.width * img.height > MAX_IMAGE_PIXELS:
            raise UploadRejected("This image is too large. Please upload a smaller photo or a PDF.")
        img.load()
        img = ImageOps.exif_transpose(img)
        out = io.BytesIO()
        if content_type == "image/jpeg":
            if img.mode not in ("RGB", "L", "CMYK"):
                img = img.convert("RGB")
            img.save(out, format="JPEG", quality=92)
        else:
            if img.mode not in ("RGB", "RGBA", "L", "LA", "P", "1", "I;16"):
                img = img.convert("RGBA")
            img.save(out, format="PNG")
        return out.getvalue()
    except UploadRejected:
        raise
    except Exception as e:
        log.info("upload: unreadable image (%s)", type(e).__name__)
        raise UploadRejected("We couldn't open this image. Please upload a JPEG, a PNG or a PDF.")


def clean_upload(data: bytes, content_type: str):
    """Returns the bytes to store. Raises UploadRejected with a message for the person."""
    if content_type == "application/pdf":
        return clean_pdf(data)[0]
    if content_type in ("image/png", "image/jpeg"):
        return clean_image(data, content_type)
    raise UploadRejected("Only PDF, PNG or JPEG files are accepted")
