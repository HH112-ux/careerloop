"""Prepare a static OFL font offline, without shipping the font in the repository."""
import hashlib
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from fontTools.ttLib import TTFont
from fontTools.varLib.instancer import instantiateVariableFont

SOURCE_HASH = "a3041811a78c361b1de50f953c805e0244951c21c5bd412f7232ef0d899af0da"


class Command(BaseCommand):
    help = "从固定 Noto Sans SC 可变字体生成终审 PDF 专用字库"

    def add_arguments(self, parser):
        parser.add_argument("source", type=Path)

    def handle(self, source, **options):
        if hashlib.sha256(source.read_bytes()).hexdigest() != SOURCE_HASH:
            raise CommandError("字体文件与固定版本不符。")
        font = TTFont(source, recalcTimestamp=False)
        instantiateVariableFont(font, {"wght": 400}, inplace=True)
        # Chromium maps shared glyph IDs back to the lowest code point. Prefer
        # unified ideographs over Kangxi radical aliases in the ToUnicode map.
        unified = {g for c, g in font.getBestCmap().items() if 0x3400 <= c <= 0x9FFF}
        for table in font["cmap"].tables:
            if table.isUnicode():
                for code, glyph in list(table.cmap.items()):
                    if 0x2E80 <= code <= 0x2FDF and glyph in unified:
                        del table.cmap[code]
        names = {1: "CareerLoop SC", 2: "Regular", 3: "CareerLoopSC-Regular",
                 4: "CareerLoop SC Regular", 6: "CareerLoopSC-Regular",
                 16: "CareerLoop SC", 17: "Regular"}
        for record in font["name"].names:
            if record.nameID in names:
                record.string = names[record.nameID].encode(record.getEncoding())
        font.save(settings.PRIVATE_DIR / "review.ttf")
        self.stdout.write("终审字体已准备。")
