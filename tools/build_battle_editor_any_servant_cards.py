"""Bake the editor's wildcard cards with the command-card composition profile."""

from pathlib import Path
import sys

import cv2
import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent.battle.card_composer import CommandCardComposer


OUTPUT = ROOT / 'web/battle-editor/src/assets/any-servant'
SIZE = (226, 246)
SHARED = '_composition/shared/'
PREVIEW_ID = 1


def hood_portrait():
    # Oversample the folds and face opening before resizing to the portrait layer.
    zoom = 4
    portrait = Image.new('RGBA', (256 * zoom, 256 * zoom))
    draw = ImageDraw.Draw(portrait)

    def layer(color, points):
        draw.polygon([(x * zoom, y * zoom) for x, y in points], fill=color)

    # Cloak, hood and deep face opening.
    layer('#0a0c14', [(19, 225), (34, 192), (54, 171), (77, 154), (72, 139),
                      (65, 117), (66, 89), (76, 60), (93, 35), (114, 17),
                      (133, 9), (153, 18), (176, 37), (191, 61), (199, 89),
                      (198, 115), (189, 137), (178, 150), (205, 169), (223, 191),
                      (237, 221), (244, 250), (12, 250)])
    layer('#272d3d', [(20, 230), (38, 194), (59, 172), (82, 156), (99, 162),
                      (108, 183), (143, 199), (170, 172), (179, 155), (202, 173),
                      (219, 192), (234, 224), (242, 250), (15, 250)])
    layer('#41495c', [(72, 116), (70, 93), (80, 63), (97, 38), (115, 22),
                      (133, 14), (148, 23), (170, 43), (184, 66), (190, 87),
                      (173, 61), (151, 44), (131, 43), (110, 55), (91, 80),
                      (83, 110), (85, 128), (94, 149), (82, 141)])
    layer('#343b4c', [(133, 14), (151, 22), (174, 42), (188, 64), (194, 90),
                      (192, 113), (184, 136), (168, 151), (150, 163),
                      (164, 137), (174, 112), (177, 91), (168, 65), (152, 46)])
    layer('#525a6c', [(72, 97), (79, 68), (97, 38), (115, 22), (133, 14),
                      (151, 22), (168, 36), (150, 28), (134, 25), (117, 31),
                      (100, 46), (86, 69)])
    layer('#181d2b', [(78, 109), (87, 80), (106, 55), (131, 42), (151, 43),
                      (171, 60), (182, 86), (182, 104), (175, 129), (159, 155),
                      (143, 172), (115, 165), (95, 152), (84, 130)])
    layer('#05070d', [(89, 111), (96, 88), (114, 66), (134, 54), (149, 55),
                      (164, 70), (173, 92), (172, 110), (163, 132), (150, 149),
                      (136, 160), (113, 151), (100, 135)])
    layer('#41495c', [(42, 196), (61, 176), (83, 161), (101, 170), (109, 186),
                      (89, 181), (76, 184), (58, 207), (52, 228), (36, 248),
                      (27, 248), (38, 220)])
    layer('#131927', [(85, 154), (106, 163), (136, 178), (164, 163), (177, 151),
                      (194, 167), (178, 189), (157, 205), (132, 220), (110, 208),
                      (91, 187), (76, 174)])
    layer('#3a4354', [(88, 156), (109, 168), (131, 181), (154, 180), (177, 155),
                      (183, 162), (167, 184), (150, 196), (132, 203), (111, 193),
                      (97, 177)])
    layer('#181d2c', [(187, 188), (206, 177), (221, 199), (232, 226), (240, 250),
                      (197, 250), (201, 236), (199, 217)])
    portrait = portrait.resize((256, 256), Image.Resampling.LANCZOS)
    fade = Image.new('L', (256, 256), 255)
    fade.paste(ImageOps.invert(Image.linear_gradient('L')).resize((256, 26)), (0, 228))
    portrait.putalpha(ImageChops.multiply(portrait.getchannel('A'), fade))
    return portrait


def np_emblem():
    emblem = Image.new('RGBA', (185 * 3, 133 * 3))
    draw = ImageDraw.Draw(emblem)
    # Neutral rays under the NP lettering, distinct from the three card symbols.
    for color, points in (
        ('#55505c', [(92, 1), (109, 45), (162, 23), (138, 57), (184, 66), (138, 75),
                      (162, 109), (109, 89), (92, 132), (75, 89), (22, 109), (46, 75),
                      (0, 66), (46, 57), (22, 23), (75, 45)]),
        ('#a69b8a', [(92, 8), (105, 49), (152, 31), (124, 60), (169, 66), (124, 72),
                      (152, 101), (105, 83), (92, 124), (79, 83), (32, 101), (60, 72),
                      (15, 66), (60, 60), (32, 31), (79, 49)]),
        ('#f0deac', [(92, 15), (103, 51), (141, 38), (114, 62), (146, 66), (114, 71),
                      (141, 94), (103, 82), (92, 117), (81, 82), (43, 94), (70, 71),
                      (38, 66), (70, 62), (43, 38), (81, 51)]),
    ):
        draw.polygon([(x * 3, y * 3) for x, y in points], fill=color)
    return emblem.resize((185, 133), Image.Resampling.LANCZOS)


def np_lettering():
    # Match the outlined gold lettering style with a generic title glyph.
    mask = Image.new('L', (256, 128))
    draw = ImageDraw.Draw(mask)
    draw.polygon([(25, 21), (67, 21), (112, 76), (112, 31), (99, 27), (99, 21),
                  (137, 21), (137, 27), (125, 31), (125, 104), (109, 104),
                  (48, 33), (48, 93), (62, 98), (62, 104), (25, 104), (25, 98),
                  (35, 93), (35, 32), (25, 27)], fill=255)
    draw.polygon([(145, 21), (202, 21), (220, 25), (230, 34), (234, 46), (231, 59),
                  (222, 68), (207, 73), (179, 74), (179, 94), (193, 98), (193, 104),
                  (145, 104), (145, 98), (155, 93), (155, 32), (145, 27)], fill=255)
    draw.polygon([(179, 32), (192, 32), (202, 36), (207, 44), (207, 52),
                  (201, 60), (191, 63), (179, 63)], fill=0)
    label = Image.new('RGBA', (256, 256))
    label.paste('#c7b58a', (0, 0), mask.filter(ImageFilter.MaxFilter(17)))
    label.paste('#17130e', (0, 0), mask.filter(ImageFilter.MaxFilter(11)))
    gradient = Image.linear_gradient('L').resize((256, 128))
    gold = ImageOps.colorize(gradient, '#fffaf0', '#a37c32')
    label.paste(gold, (0, 0), mask)
    return label


def bgra(image):
    return cv2.cvtColor(np.asarray(image), cv2.COLOR_RGBA2BGRA)


class PreviewComposer(CommandCardComposer):
    """Substitute only the portrait and NP layers in the offline rendering tool."""

    def __init__(self, *, neutral_np=False):
        super().__init__(cache_size=0)
        self.neutral_np = neutral_np
        self.portrait = bgra(hood_portrait())
        self.emblem = bgra(np_emblem())
        self.lettering = bgra(np_lettering())

    def _read(self, relative, *, expected, region='JP', localized_only=False):
        if relative == f'{PREVIEW_ID}/card_servant_1.png':
            return self.portrait
        if relative == f'_composition/np/{PREVIEW_ID}/card_servant_np.png':
            return self.lettering
        if region == 'JP' and self.neutral_np and relative == SHARED + 'card_icon_buster.png':
            return self.emblem
        original = super()._read(relative, expected=expected, region=region, localized_only=localized_only)
        if relative == SHARED + 'card_bg_npbuster.png':
            pixels = Image.fromarray(cv2.cvtColor(original, cv2.COLOR_BGRA2RGBA))
            neutral = ImageOps.colorize(pixels.convert('L'), '#2e2b3b', '#fff5d9').convert('RGBA')
            neutral.putalpha(pixels.getchannel('A'))
            return bgra(neutral)
        return original


def main():
    composer = PreviewComposer()
    cards = {
        f'{region.lower()}-{color}': composer.compose(PREVIEW_ID, color, region=region)
        for region in ('JP', 'CN') for color in ('buster', 'arts', 'quick')
    }
    cards['np'] = PreviewComposer(neutral_np=True).compose(PREVIEW_ID, 'buster', card_type='np', region='JP')

    # Use one frame of reference so the portrait never moves when the color changes.
    left = min(-card.anchor[0] for card in cards.values())
    top = min(-card.anchor[1] for card in cards.values())
    right = max(card.bgra.shape[1] - card.anchor[0] for card in cards.values())
    bottom = max(card.bgra.shape[0] - card.anchor[1] for card in cards.values())
    canvas_size = (round(right - left), round(bottom - top))
    fitted = ImageOps.contain(Image.new('RGBA', canvas_size), SIZE).size
    OUTPUT.mkdir(parents=True, exist_ok=True)
    for name, card in cards.items():
        canvas = Image.new('RGBA', canvas_size)
        layer = Image.fromarray(cv2.cvtColor(card.bgra, cv2.COLOR_BGRA2RGBA))
        canvas.alpha_composite(layer, (round(-left - card.anchor[0]), round(-top - card.anchor[1])))
        canvas = canvas.resize(fitted, Image.Resampling.LANCZOS)
        tile = Image.new('RGBA', SIZE)
        tile.alpha_composite(canvas, ((SIZE[0] - fitted[0]) // 2, (SIZE[1] - fitted[1]) // 2))
        tile.save(OUTPUT / f'{name}.png', optimize=True)


if __name__ == '__main__':
    main()
