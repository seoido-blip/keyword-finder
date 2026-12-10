"""
지도 사진에서 글자 읽기 (Tesseract OCR).
공용 사이트(Streamlit Cloud)는 packages.txt 의 tesseract-ocr·tesseract-ocr-kor 로 설치된다.
내 PC 에 Tesseract 가 없으면 available() 이 False → 화면에서 안내만 한다.
"""

from __future__ import annotations

import io
import shutil
import subprocess


def available() -> bool:
    return shutil.which("tesseract") is not None


def image_text(data: bytes) -> str:
    """사진(바이트) → 읽은 글자 (줄 단위)"""
    if not available():
        raise RuntimeError("이 컴퓨터에는 사진 글자 읽기(Tesseract)가 설치돼 있지 않아요. 공용 사이트에서는 바로 쓸 수 있어요.")
    from PIL import Image, ImageOps

    img = Image.open(io.BytesIO(data)).convert("L")
    if img.width < 1600:  # 작은 지도 글자는 키워야 잘 읽힌다
        s = 1600 / img.width
        img = img.resize((int(img.width * s), int(img.height * s)))
    img = ImageOps.autocontrast(img)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    r = subprocess.run(["tesseract", "stdin", "stdout", "-l", "kor+eng", "--psm", "11"],
                       input=buf.getvalue(), capture_output=True, timeout=60)
    if r.returncode != 0:
        raise RuntimeError(f"사진 글자 읽기 실패: {r.stderr.decode('utf-8', 'ignore')[:200]}")
    return r.stdout.decode("utf-8", "ignore")
