"""Sports posters. All drawing uses the existing channel assets and Persian fonts."""

import random
import re
from io import BytesIO

from PIL import Image, ImageColor, ImageDraw, ImageOps

import news_cards as cards

# Ground, type, secondary ink, highlight, contrast ink, deep shade.
PALETTES = {
    'red': ('#aa001f', '#fff5e3', '#ffc0b0', '#ffd776', '#300716', '#55011b'),
    'cream': ('#f5edda', '#2e131f', '#715052', '#ba0026', '#fff7e8', '#e3cfb0'),
    'black': ('#101a22', '#fbf5e7', '#b6cbcc', '#65e4cc', '#0b2730', '#071016'),
}


def blend(a, b, ratio):
    return tuple(round(x + (y - x) * ratio) for x, y in zip(ImageColor.getrgb(a), ImageColor.getrgb(b)))


class Poster:
    def __init__(self, font, theme, story):
        self.bg, self.ink, self.soft, self.accent, self.on, self.deep = PALETTES[theme]
        self.path = cards.font_for_card(font)
        self.theme = theme
        self.height = 1920 if story else 1350
        self.top = 190 if story else 58
        self.bottom = self.height - (320 if story else 165)
        self.canvas = Image.new('RGB', (1080, self.height), self.bg)
        self.draw = ImageDraw.Draw(self.canvas)

    def at(self, fraction):
        return round(self.top + (self.bottom - self.top) * fraction)

    def text(self, x, y, value, width, size, color=None, weight=820, *, align='m', lines=1, height=None):
        value = cards._clean(str(value))
        if not value:
            raise ValueError('متن خالی یا ناخواناست. لطفاً متن ساده بفرست.')
        for px in range(int(size), 18, -2):
            font = cards._font(self.path, px, weight)
            rows, segment = [], ''
            for word in value.split():
                candidate = (segment + ' ' + word).strip()
                if segment and font.getlength(cards._shaped(candidate), **cards.RTL_LAYOUT) > width:
                    rows.append(segment)
                    segment = word
                else:
                    segment = candidate
            rows.append(segment)
            if len(rows) > lines:
                continue
            if len(rows) > 1 and len(rows[-1].split()) == 1 and len(rows[-2].split()) > 2:
                start, last = rows[-2].rsplit(' ', 1)
                ending = last + ' ' + rows[-1]
                if font.getlength(cards._shaped(ending), **cards.RTL_LAYOUT) <= width:
                    rows[-2:] = [start, ending]
            shaped = [cards._shaped(row) for row in rows]
            bounds = [font.getbbox(row, **cards.RTL_LAYOUT) for row in shaped]
            if any(right - left > width for left, _, right, _ in bounds):
                continue
            step = round(px * 1.4)
            if height and step * (len(rows) - 1) + max(b - t for _, t, _, b in bounds) > height:
                continue
            for i, (row, (l, t, r, b)) in enumerate(zip(shaped, bounds)):
                dx = {'m': (l + r) // 2, 'l': l, 'r': r}[align]
                self.draw.text(
                    (x - dx, round(y + (i - (len(rows) - 1) / 2) * step) - (t + b) // 2),
                    row,
                    font=font,
                    fill=color or self.ink,
                    **cards.RTL_LAYOUT,
                )
            return
        raise ValueError('این متن در کارت جا نمی‌شود. عبارت کوتاه‌تری بفرست.')

    def footer(self, date):
        y = self.bottom + 85
        self.draw.line(
            (66, self.bottom + 13, 1014, self.bottom + 13), fill=blend(self.bg, self.ink, 0.42), width=2
        )
        with Image.open(
            cards.ASSETS / ('logo-red.png' if self.theme == 'cream' else 'logo-cream.png')
        ) as logo:
            logo = logo.convert('RGBA')
            logo.thumbnail((235, 85), Image.Resampling.LANCZOS)
            self.canvas.paste(logo, (1014 - logo.width, y - logo.height // 2), logo)
        self.text(66, y, date, 380, 34, self.ink, 570, align='l')

    def stadium(self, horizon, tiers=12):
        """Two tiers of seats, aisles, cantilever truss and floodlights."""
        d = self.draw
        rng = random.Random(1984)
        roof = horizon - 20 * tiers - 56
        curve = 0.00031 * tiers / 12
        for i in range(36):
            x = i * 32 - 32
            y = roof - round(curve * (x - 540) ** 2)
            dy = roof - round(curve * (x + 32 - 540) ** 2)
            d.polygon([(x, y), (x + 32, dy), (x + 32, horizon), (x, horizon)], fill=self.deep)
            d.line([(x, y), (x + 16, y - 34), (x + 32, dy)], fill=self.soft, width=2)
            d.line((x, y - 34, x + 32, dy - 34), fill=self.soft, width=3)
            if i % 3 == 0:
                for k in range(7):
                    d.rectangle((x + k * 7, y + 6, x + k * 7 + 4, y + 14), fill=self.ink)
        for i in range(2 * tiers):
            for j in range(135):
                x = j * 8 + rng.randint(-1, 1)
                y = horizon - 15 - i * 10 - round(curve * 0.77 * (x - 540) ** 2) - (18 if i >= tiers else 0)
                if (x + i * 2) % 170 < 15:
                    continue
                d.rectangle(
                    (x, y, x + 4, y + 5),
                    fill=blend(self.deep, self.ink, rng.choice([0.1, 0.14, 0.2, 0.27, 0.5, 0.75])),
                )
        d.rectangle((0, horizon - 8, 1080, horizon), fill=self.accent)
        d.rectangle((0, horizon + 1, 1080, horizon + 35), fill=self.deep)
        for x in range(-300, 1450, 120):
            d.line((540 + (x - 540) * 0.67, horizon, x, horizon + 35), fill=self.bg, width=4)

    def fixture(self, data, rows, badges):
        t, d = self.at, self.draw
        venue = data.get('venue')
        self.stadium(t(0.887 if venue else 0.95), (4 if venue else 6) + (2 if self.height > 1350 else 0))
        self.text(540, t(0.056), data.get('competition') or 'روز مسابقه', 900, 72)
        self.text(540, t(0.202), rows[2].split('|')[-1].replace('تهران', ''), 880, 190, self.accent, 940)
        self.text(540, t(0.321), rows[2].split('|')[0] + ' · به وقت تهران', 900, 37, self.ink, 550)
        for index, x in enumerate([792, 288]):
            y = t(0.481)
            if badges:
                mark = ImageOps.contain(badges[index].convert('RGBA'), (200, 200))
                self.canvas.paste(mark, (x - mark.width // 2, y - mark.height // 2), mark)
            else:
                pts = [
                    (x - 95, y - 87),
                    (x, y - 104),
                    (x + 95, y - 87),
                    (x + 88, y + 30),
                    (x + 67, y + 71),
                    (x, y + 110),
                    (x - 67, y + 71),
                    (x - 88, y + 30),
                ]
                d.polygon(pts, fill=self.ink if not index else self.deep, outline=self.ink, width=5)
                d.polygon(
                    [(x + (u - x) * 0.89, y + (v - y) * 0.89) for u, v in pts],
                    outline=self.bg if not index else self.soft,
                    width=2,
                )
                self.text(
                    x,
                    y - 4,
                    ''.join(w[0] for w in rows[index].split()[:3]),
                    138,
                    94,
                    self.bg if not index else self.ink,
                    930,
                )
            self.text(x, t(0.642), rows[index], 450, 59, self.ink, 900, lines=2, height=110)
        self.text(540, t(0.481), 'مقابل', 160, 38, self.ink)
        if venue:
            self.text(540, t(0.963), venue, 940, 49)

    def shirt(self, x, y, size, fill, edge):
        def xy(a, b):
            return (round(x + a * size), round(y + b * size))

        pts = [
            (-0.18, -0.47),
            (-0.41, -0.38),
            (-0.56, -0.09),
            (-0.35, 0.03),
            (-0.29, -0.09),
            (-0.29, 0.47),
            (0.29, 0.47),
            (0.29, -0.09),
            (0.35, 0.03),
            (0.56, -0.09),
            (0.41, -0.38),
            (0.18, -0.47),
        ]
        d = self.draw
        d.polygon([xy(*p) for p in pts], fill=fill, outline=edge, width=max(1, int(size / 45)))
        d.polygon([xy(-0.18, -0.47), xy(0, -0.27), xy(0.18, -0.47)], fill=edge)
        for side in (1, -1):
            d.line(
                [xy(0.54 * side, -0.13), xy(0.34 * side, -0.02)], fill=edge, width=max(2, int(size * 0.036))
            )
        if size > 200:
            for i in range(-4, 5):
                for offset in (-0.004, 0.004):
                    stripe = i * 0.057 + offset
                    start = -0.42 if abs(i) > 3 else -0.46 + max(0, 0.18 - abs(stripe)) * 1.12
                    d.line([xy(stripe, start), xy(stripe, 0.44)], fill=blend(fill, edge, 0.22), width=2)
            for side in (1, -1):
                d.line(
                    [xy(0.18 * side, -0.445), xy(0.39 * side, -0.36), xy(0.485 * side, -0.17)],
                    fill=edge,
                    width=4,
                )
                d.line(
                    [xy(0.31 * side, -0.19), xy(0.217 * side, 0.08), xy(0.259 * side, 0.44)],
                    fill=edge,
                    width=4,
                )
            d.line([xy(-0.265, 0.425), xy(0.265, 0.425)], fill=edge, width=3)
            asset = 'logo-red.png' if self.theme == 'cream' else 'logo-cream.png'
            with Image.open(cards.ASSETS / asset) as logo:
                bird = logo.crop((0, 0, round(logo.width * 0.23), logo.height)).convert('RGBA')
                bird = ImageOps.contain(bird, (133, 196), Image.Resampling.LANCZOS)
                self.canvas.paste(bird, (x - bird.width // 2, y - bird.height // 2 + 37), bird)

    def pitch(self, title, data, rows):
        self.text(1005, self.at(0.05), title, 640, 72, align='r')
        self.text(65, self.at(0.05), ' - '.join(map(str, data['formation'])), 295, 48, self.accent, align='l')
        top, end = self.at(0.14), self.at(0.975)
        d = self.draw
        line = blend(self.deep, self.ink, 0.43)

        def point(x, y):
            return round(540 + (x - 0.5) * (882 + 162 * y)), round(top + (end - top) * y)

        for i in range(12):
            a, b = i / 12, (i + 1) / 12
            d.polygon(
                [point(0, a), point(1, a), point(1, b), point(0, b)],
                fill=blend(self.deep, self.bg, 0.19 if i % 2 else 0.04),
            )

        def box(x0, y0, x1, y1):
            d.line(
                [point(x0, y0), point(x1, y0), point(x1, y1), point(x0, y1), point(x0, y0)],
                fill=line,
                width=3,
            )

        box(0, 0, 1, 1)
        d.line([point(0, 0.5), point(1, 0.5)], fill=line, width=3)
        d.ellipse([point(0.398, 0.418), point(0.602, 0.582)], outline=line, width=3)
        for y, sign in [(0, 1), (1, -1)]:
            box(0.235, y, 0.765, y + sign * 0.155)
            box(0.37, y, 0.63, y + sign * 0.065)
        bands = [1, *data['formation']]
        index = 0
        for i, count in enumerate(bands):
            for j in range(count):
                x, y = point(1 - (j + 0.5) / count, 1 - (i + 0.5) / len(bands))
                self.shirt(
                    x,
                    y - 20,
                    87 if len(bands) < 6 else 72,
                    self.accent if i == 0 else self.ink,
                    self.on if i == 0 else self.deep,
                )
                w = min(255, (890 // count) - 8)
                d.rectangle((x - w // 2, y + 22, x + w // 2, y + 68), fill=self.deep)
                self.text(x, y + 45, rows[index], w - 8, 33)
                index += 1

    def score(self, title, data, rows):
        t, d = self.at, self.draw
        d.rectangle((0, 0, 1080, t(0.487)), fill=self.deep)
        d.rectangle((0, t(0.487), 1080, t(0.487) + 7), fill=self.accent)
        for side in (-1, 1):
            for i in range(8):
                for j in range(3):
                    x, y = 540 + side * (260 + i * 31), t(0.05) + (j - 1) * 17
                    d.ellipse((x - 5, y - 5, x + 5, y + 5), fill=blend(self.deep, self.ink, 0.84 - i * 0.085))
        self.text(540, t(0.05), title, 488, 63)
        goals = re.split('[-:]', data['score'])
        for i, x in enumerate([787, 293]):
            self.text(x, t(0.232), goals[i], 410, 273, self.accent, 960)
            self.text(x, t(0.404), data[['home', 'away'][i]], 450, 61, lines=2, height=128)
        for offset in (-35, 35):
            d.ellipse((527, t(0.232) + offset - 13, 553, t(0.232) + offset + 13), fill=self.ink)
        if not rows[1:]:
            self.stadium(t(0.922))
            return
        bars = 0 if title == 'گل‌زنان' else len(data.get('stats') or [])
        self.table(rows[1:], t(0.51), self.bottom - 15, bars)

    def table(self, rows, start, end, bars):
        slot = (end - start) / len(rows)
        for i, line in enumerate(rows):
            y = round(start + (i + 0.5) * slot)
            d = self.draw
            if i < bars:
                a, label, b = line.split('  |  ', 2)
                px = min(68, int(slot * 0.44))
                self.text(926, y - 8, a, 173, px, self.accent, 910)
                self.text(154, y - 8, b, 173, px, self.ink, 910)
                self.text(540, y - 8, label, 548, min(46, px), weight=620)
                values = [re.fullmatch(r'(\d{1,12}(?:[.٫]\d+)?)\s*[%٪]?', v) for v in (a, b)]
                if all(values):
                    v1, v2 = [float(m[1].replace('٫', '.')) for m in values]
                    high = max(v1, v2, 1)
                    baseline = y + int(slot * 0.28)
                    for value, side, fill in [(v1, 1, self.accent), (v2, -1, self.ink)]:
                        x0 = 540 + 9 * side
                        d.line(
                            (x0, baseline, x0 + 415 * side, baseline),
                            fill=blend(self.ink, self.bg, 0.83),
                            width=8,
                        )
                        if value:
                            d.line(
                                (x0, baseline, x0 + round(415 * value / high) * side, baseline),
                                fill=fill,
                                width=10,
                            )
            else:
                name, _, minute = line.rpartition('  |  ')
                self.text(1002, y, name, 508, min(65, slot * 0.53), align='r')
                self.text(76, y, minute, 395, min(45, slot * 0.45), self.accent, align='l')
            if i and not bars:
                d.line((74, int(y - slot / 2), 1006, int(y - slot / 2)), fill=self.soft, width=1)

    def comparison(self, title, data, rows):
        self.draw.polygon([(0, 0), (1080, 0), (1080, self.at(0.30)), (0, self.at(0.23))], fill=self.deep)
        self.text(540, self.at(0.044), title, 900, 48, self.soft if self.theme != 'cream' else self.ink)
        self.text(794, self.at(0.159), data['first'], 465, 88, self.accent, 950, lines=2, height=151)
        self.text(286, self.at(0.159), data['second'], 465, 88, self.ink, 950, lines=2, height=151)
        self.draw.line((515, self.at(0.206), 564, self.at(0.113)), fill=self.soft, width=4)
        n = len(rows) - 1
        self.table(rows[1:], self.at(0.325 if n > 2 else 0.435), self.at(0.97 if n > 2 else 0.87), n)

    def quote(self, rows, photo):
        d, t = self.draw, self.at
        if photo is not None:
            bottom = t(0.48)
            self.canvas.paste(cards._picture(photo, (1080, bottom), self.bg, 0.6, 255, centering=(0.5, 0)))
        y = t(0.456 if photo is not None else 0.21)
        for x in (794, 916):
            d.ellipse((x, y - 90, x + 98, y + 8), fill=self.accent)
            d.polygon([(x + 98, y - 45), (x + 23, y + 69), (x, y + 69), (x + 17, y - 25)], fill=self.accent)
        first = y + 95
        limit = t(0.83)
        self.text(
            1000,
            (first + limit) // 2,
            rows[0][1:-1],
            915,
            86,
            weight=900,
            align='r',
            lines=7,
            height=limit - first,
        )
        d.line((927, t(0.925), 1000, t(0.925)), fill=self.accent, width=9)
        self.text(900, t(0.925), rows[1], 805, 51, self.ink, 650, align='r')

    def transfer(self, title, rows):
        t = self.at
        d = self.draw
        for i in range(9):
            y = t(0.21) + i * 36
            d.polygon(
                [(0, y + 160), (1080, y - 132), (1080, y - 115), (0, y + 177)],
                fill=blend(self.deep, self.ink, 0.06 + i * 0.012),
            )
        self.shirt(540, t(0.37), min(612, t(0.66) - t(0.1)), self.deep, self.ink)
        self.text(540, t(0.05), title, 920, 63)
        self.text(540, t(0.764), rows[0], 944, 105, self.ink, 950)
        self.text(540, t(0.902), '   '.join(rows[1:]), 924, 53, self.accent, 720, lines=2, height=134)

    def list_card(self, title, data, rows, upcoming):
        t, d = self.at, self.draw
        self.text(1000, t(0.084), title, 760, 82, align='r')
        if upcoming:
            d.rectangle((80, t(0.03), 212, t(0.145)), outline=self.ink, width=7)
            for x in (111, 179):
                d.line((x, t(0.01), x, t(0.06)), fill=self.ink, width=10)
            d.line((80, t(0.073), 212, t(0.073)), fill=self.ink, width=7)
            self.text(146, t(0.11), '۵', 75, 46, self.accent)
        else:
            for i in range(2):
                w, h = (25, 72) if i else (72, 25)
                d.rectangle((148 - w, t(0.08) - h, 148 + w, t(0.08) + h), fill=self.accent)
        start = t(0.208)
        slot = min((t(0.98) - start) / len(rows), self.at(0.42) - self.top)
        if len(rows) == 1:
            start += int(slot * 0.24)
        if upcoming:
            d.line((665, start + slot / 2, 665, start + 4.5 * slot), fill=self.soft, width=3)
        elif len(rows) <= 2:
            y = t(0.79) if len(rows) == 1 else t(0.19)
            if len(rows) == 2:
                start += 55
                slot -= 28
            d.line(
                [
                    (62, y),
                    (365, y),
                    (400, y - 17),
                    (446, y + 14),
                    (498, y - 54),
                    (527, y + 48),
                    (578, y - 19),
                    (647, y),
                    (1010, y),
                ],
                fill=self.accent,
                width=5,
            )
        for i, row in enumerate(rows):
            y = round(start + (i + 0.5) * slot)
            if upcoming:
                name, date, clock = (s.strip() for s in row.rsplit('|', 2))
                d.ellipse(
                    (649, y - 16, 681, y + 16),
                    fill=self.accent if i == 0 else self.bg,
                    outline=self.accent,
                    width=4,
                )
                self.text(1002, y - 28, clock.split()[0], 290, 63, self.accent, 900, align='r')
                self.text(1002, y + 34, date, 290, 34, self.soft, 560, align='r')
                self.text(602, y, name, 545, 61, align='r')
                continue
            else:
                person = data['injuries'][i]
                self.text(997, y, person['player'], 424, min(64, slot * 0.49), align='r')
                status = person['status']
                self.text(
                    69,
                    y - (19 if person.get('return') else 0),
                    status,
                    475,
                    min(45, slot * 0.38),
                    self.ink,
                    680,
                    align='l',
                    lines=1 if person.get('return') else 2,
                    height=slot * 0.83,
                )
                if person.get('return'):
                    self.text(69, y + 24, person['return'], 475, 30, self.accent, align='l')
            d.line((70, int(y - slot / 2), 1006, int(y - slot / 2)), fill=self.soft, width=2)


def draw_poster(kind, title, rows, data, font, theme, story, badges, photo, date):
    p = Poster(font, theme, story)
    if kind == 'fixture':
        p.fixture(data, rows, badges)
    elif kind == 'xi':
        p.pitch(title, data, rows)
    elif kind in ('scorers', 'half', 'final'):
        p.score(title, data, rows)
    elif kind == 'compare':
        p.comparison(title, data, rows)
    elif kind == 'quote':
        p.quote(rows, photo)
    elif kind == 'transfer':
        p.transfer(title, rows)
    else:
        p.list_card(title, data, rows, kind == 'next')
    p.footer(date)
    output = BytesIO()
    p.canvas.save(output, format='JPEG', quality=94, subsampling=0)
    return output.getvalue()
