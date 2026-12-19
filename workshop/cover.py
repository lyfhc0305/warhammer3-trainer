"""Draw original Workshop thumbnails without game artwork."""
from PIL import Image, ImageDraw, ImageFont

def cover(path, key, title, version):
    index = ['core', 'towns', 'slots', 'army', 'agents'].index(key)
    hue = [(16, 85, 79), (45, 71, 111), (99, 59, 100), (132, 44, 35), (91, 85, 43)][index]
    im = Image.new('RGB', (1024, 1024))
    d = ImageDraw.Draw(im)
    gold, ivory = '#d9b57a', '#fff3cf'
    for y in range(1024):
        t = 1 - abs(y - 290) / 850
        d.line((0, y, 1024, y), fill=tuple(int(9 + v*t*t) for v in hue))
    for edge, w in [(32, 5), (45, 2)]:
        d.rectangle((edge, edge, 1024-edge, 1024-edge), outline=gold, width=w)
    def label(y, s, size, color=ivory):
        font = ImageFont.truetype('msyhbd.ttc', size)
        d.text((512, y), s, font=font, fill=color, anchor='mm')
    label(118, 'W H 3    /    单 人 战 役', 38, gold)
    for r in (204, 188):
        d.line([(512, 390-r), (512+r, 390), (512, 390+r), (512-r, 390), (512, 390-r)], gold, 5)
    label(380, ['F9', 'Ⅴ', '12', '军', '谍'][index], 144)
    label(681, title, min(144, 850//len(title)))
    label(818, ['主包', '城镇方案 A', '方案 B · 五级 + 12 / 6 格', '战斗附加包', '战役附加包'][index], 52, gold)
    label(923, 'WH3PT     /     v' + version, 32)
    im.resize((512, 512), Image.Resampling.LANCZOS).save(path)
