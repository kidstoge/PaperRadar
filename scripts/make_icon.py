"""生成 PaperRadar 应用图标（1024 逻辑像素 -> 导出 PNG/ICO）。"""
from __future__ import annotations

import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "static"
S = 2  # 超采样倍数
W = 1024 * S


def sc(*values: float) -> list[float]:
    return [v * S for v in values]


def mix(c1: tuple[int, int, int], c2: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    return tuple(int(c1[i] + (c2[i] - c1[i]) * t) for i in range(3))


def rounded_line(draw: ImageDraw.ImageDraw, points, fill, width: int):
    draw.line(points, fill=fill, width=width, joint="curve")
    r = width / 2
    for x, y in (points[0], points[-1]):
        draw.ellipse([x - r, y - r, x + r, y + r], fill=fill)


def build_icon() -> Image.Image:
    # 1. 背景：深空蓝到皇家蓝的纵向渐变，加一层青蓝色光晕
    background = Image.new("RGB", (W, W), "#0b1220")
    bg_draw = ImageDraw.Draw(background)
    top = (7, 14, 30)
    bottom = (28, 64, 155)
    for y in range(W):
        color = mix(top, bottom, y / (W - 1))
        bg_draw.line([(0, y), (W, y)], fill=color)
    canvas = background.convert("RGBA")

    glow = Image.new("RGBA", (W, W), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.ellipse(sc(520, -280, 1280, 580), fill=(14, 165, 233, 120))
    gd.ellipse(sc(620, 120, 1180, 700), fill=(37, 99, 235, 100))
    gd.ellipse(sc(-300, 560, 300, 1160), fill=(13, 148, 136, 68))
    glow = glow.filter(ImageFilter.GaussianBlur(130 * S))
    canvas = Image.alpha_composite(canvas, glow)

    # 2. 雷达扫描：同心圆 + 右上扫描扇区 + 高亮弧
    radar = Image.new("RGBA", (W, W), (0, 0, 0, 0))
    rd = ImageDraw.Draw(radar)
    cx, cy = 512 * S, 512 * S
    for radius, alpha, width in ((252, 98, 15), (374, 75, 11), (500, 46, 9)):
        rd.ellipse(
            [cx - radius * S, cy - radius * S, cx + radius * S, cy + radius * S],
            outline=(191, 219, 254, alpha),
            width=width * S,
        )
    # 扫描扇区
    wedge_r = 495 * S
    wedge_points = [(cx, cy)]
    for angle in range(-80, -19, 4):
        rad = math.radians(angle)
        wedge_points.append((cx + wedge_r * math.cos(rad), cy + wedge_r * math.sin(rad)))
    rd.polygon(wedge_points, fill=(56, 189, 248, 38))
    # 高亮扫描边线
    edge_rad = math.radians(-25)
    edge_end = (cx + wedge_r * math.cos(edge_rad), cy + wedge_r * math.sin(edge_rad))
    rd.line([(cx, cy), edge_end], fill=(125, 211, 252, 170), width=11 * S)
    # 扫描弧
    rd.arc([cx - 442 * S, cy - 442 * S, cx + 442 * S, cy + 442 * S], start=-78, end=-24, fill=(103, 232, 249, 210), width=17 * S)
    rd.arc([cx - 318 * S, cy - 318 * S, cx + 318 * S, cy + 318 * S], start=-74, end=-38, fill=(94, 234, 212, 120), width=8 * S)
    # 回波亮点
    blip_r = 392 * S
    blip_a = math.radians(-55)
    bx, by = cx + blip_r * math.cos(blip_a), cy + blip_r * math.sin(blip_a)
    rd.ellipse([bx - 18 * S, by - 18 * S, bx + 18 * S, by + 18 * S], fill=(94, 234, 212, 22))
    rd.ellipse([bx - 9 * S, by - 9 * S, bx + 9 * S, by + 9 * S], fill=(94, 234, 212, 225))
    canvas = Image.alpha_composite(canvas, radar)

    # 3. 文档纸张：圆角、右上折角、阴影
    x1, y1, x2, y2 = 300, 272, 680, 748
    fold = 148
    paper_mask = Image.new("L", (W, W), 0)
    pm = ImageDraw.Draw(paper_mask)
    pm.rounded_rectangle(sc(x1, y1, x2, y2), radius=30 * S, fill=255)
    pm.polygon(sc(x2 - fold, y1 - 8, x2 + 10, y1 - 8, x2 + 10, y1 + fold), fill=0)

    shadow = Image.new("RGBA", (W, W), (0, 0, 0, 0))
    shadow.paste((4, 9, 23, 190), (0, 0), paper_mask)
    shadow = shadow.filter(ImageFilter.GaussianBlur(26 * S))
    shadow = shadow.transform((W, W), Image.AFFINE, (1, 0, 0, 0, 1, -26 * S))
    canvas = Image.alpha_composite(canvas, shadow)

    paper_fill = Image.new("RGBA", (W, W), (248, 251, 255, 255))
    canvas.paste(paper_fill, (0, 0), paper_mask)

    # 折角
    overlay = Image.new("RGBA", (W, W), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    od.polygon(
        [(x2 - fold) * S, y1 * S, (x2 - fold) * S, (y1 + fold) * S, x2 * S, (y1 + fold) * S],
        fill=(191, 219, 254, 255),
    )
    # 折角内阴影
    od.line(
        [((x2 - fold + 10) * S, (y1 + fold - 8) * S), ((x2 - 8) * S, (y1 + fold - 8) * S)],
        fill=(147, 197, 253, 150),
        width=6 * S,
    )
    # 折痕
    od.line(
        [(x2 - fold) * S, y1 * S, x2 * S, (y1 + fold) * S],
        fill=(191, 219, 254, 255),
        width=3 * S,
    )
    canvas = Image.alpha_composite(canvas, overlay)

    # 4. 文档内容：标题条、正文条、信号脉冲
    pd = ImageDraw.Draw(canvas)
    # 顶部标题条
    rounded_line(pd, [(374 * S, 430 * S), (600 * S, 430 * S)], (37, 99, 235, 255), 26 * S)
    # 正文条
    rounded_line(pd, [(374 * S, 487 * S), (552 * S, 487 * S)], (148, 163, 184, 255), 18 * S)
    rounded_line(pd, [(374 * S, 529 * S), (602 * S, 529 * S)], (203, 213, 225, 255), 18 * S)
    rounded_line(pd, [(374 * S, 571 * S), (506 * S, 571 * S)], (203, 213, 225, 255), 18 * S)
    # 信号/雷达脉冲
    pulse = [
        (374 * S, 660 * S), (424 * S, 660 * S), (446 * S, 630 * S), (468 * S, 696 * S),
        (492 * S, 640 * S), (514 * S, 660 * S), (594 * S, 660 * S),
    ]
    pd.line(pulse, fill=(14, 165, 233, 255), width=14 * S, joint="curve")
    for px, py in (pulse[0], pulse[-1]):
        pd.ellipse([px - 7 * S, py - 7 * S, px + 7 * S, py + 7 * S], fill=(14, 165, 233, 255))

    # 5. 轻微内描边与圆角裁切
    frame = Image.new("RGBA", (W, W), (0, 0, 0, 0))
    fd = ImageDraw.Draw(frame)
    fd.rounded_rectangle(sc(10, 10, 1014, 1014), radius=222 * S, outline=(255, 255, 255, 28), width=3 * S)
    canvas = Image.alpha_composite(canvas, frame)

    mask = Image.new("L", (W, W), 0)
    md = ImageDraw.Draw(mask)
    md.rounded_rectangle(sc(0, 0, 1024, 1024), radius=230 * S, fill=255)
    canvas.putalpha(mask)
    return canvas.resize((512, 512), Image.LANCZOS)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    icon = build_icon()
    icon.save(OUT / "icon.png")
    # 额外尺寸，便于检查与 favicon 回退
    icon.resize((192, 192), Image.LANCZOS).save(OUT / "icon-192.png")
    icon.save(OUT / "icon.ico", format="ICO", sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (24, 24), (16, 16)])
    print("icon written:", OUT / "icon.png", OUT / "icon.ico")


if __name__ == "__main__":
    main()
