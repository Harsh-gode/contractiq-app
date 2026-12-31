"""Builds small PDFs for tests, byte by byte, so no PDF-writing package is needed."""

import io

from pypdf import PdfReader, PdfWriter

IMAGE = "<image>"
LOGO = "<logo>"


def make_pdf(pages: list[list[str]]) -> bytes:
    """Each page is a list of printed lines. IMAGE adds a page-sized picture, LOGO a small one."""
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b"",
               b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"]
    for side in (1000, 50):
        pixels = b"\xff" * (side * side // 8 + side)
        size = f"/Width {side} /Height {side} /Length {len(pixels)}"
        header = f"<< /Type /XObject /Subtype /Image /ColorSpace /DeviceGray /BitsPerComponent 1 {size} >>"
        objects.append(header.encode() + b"\nstream\n" + pixels + b"\nendstream")
    kids = []
    for lines in pages:
        content, y = [], 760
        for line in lines:
            if line in (IMAGE, LOGO):
                content.append(f"q 500 0 0 700 50 50 cm /{'Big' if line == IMAGE else 'Small'} Do Q")
                continue
            if line:
                text = line.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")
                content.append(f"BT /F1 10 Tf 50 {y} Td ({text}) Tj ET")
            y -= 14
        images = ("/Big 4 0 R " if IMAGE in lines else "") + ("/Small 5 0 R" if LOGO in lines else "")
        stream = "\n".join(content).encode("cp1252")
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {len(objects) + 2} 0 R "
            f"/Resources << /Font << /F1 3 0 R >> /XObject << {images} >> >> >>".encode()
        )
        kids.append(f"{len(objects)} 0 R")
        objects.append(f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"\nendstream")
    objects[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>".encode()

    out, offsets = bytearray(b"%PDF-1.7\n"), []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    table = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010} 00000 n \n".encode() for o in offsets)
    out += f"trailer << /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{table}\n%%EOF".encode()
    return bytes(out)


def encrypt(data: bytes, user_password: str) -> bytes:
    writer, buffer = PdfWriter(clone_from=PdfReader(io.BytesIO(data))), io.BytesIO()
    writer.encrypt(user_password, "owner", algorithm="AES-256")
    writer.write(buffer)
    return buffer.getvalue()
