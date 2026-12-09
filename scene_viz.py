#!/usr/bin/env python3
"""scene_viz.py — top-down SVG map of a scene3d.py scene.

Usage: python3 scene_viz.py scene.json [out.svg]

Shows listener, sources, distances, azimuths and the equal-power pan gains that
scene3d.py will apply. Coordinates: x to the right, y forward (as in scene3d).
"""
import json, math, sys, os

W, H = 900, 640
CX, CY = 300, 470          # listener position on canvas
SCALE = 50.0               # pixels per metre
HEAD_W = 0.18
C_SOUND = 343.0


def fmt(x, n=2):
    return f"{x:.{n}f}"


def main():
    if len(sys.argv) < 2:
        print("usage: scene_viz.py scene.json [out.svg]")
        return 1
    scene = json.load(open(sys.argv[1]))
    out = sys.argv[2] if len(sys.argv) > 2 else os.path.splitext(sys.argv[1])[0] + '.svg'
    listener = scene.get('listener', [0.0, 0.0])
    sources = scene.get('sources', [])

    rows = []
    body = []
    maxd = 1.0
    for i, s in enumerate(sources):
        pos = s.get('pos', [0.0, 1.0])
        dx = pos[0] - listener[0]
        dy = pos[1] - listener[1]
        d = math.hypot(dx, dy)
        maxd = max(maxd, d)
        az = math.degrees(math.atan2(dx, max(dy, 1e-6)))
        pan = (math.radians(az) + math.pi / 2) / math.pi
        gL = math.cos(pan * math.pi / 2)
        gR = math.sin(pan * math.pi / 2)
        gd = 1.0 / (1.0 + d / 1.5)
        itd = (HEAD_W / C_SOUND) * math.sin(math.radians(az)) * 1000.0
        x = CX + dx * SCALE
        y = CY - dy * SCALE
        body.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="10" fill="#4af" stroke="#fff" stroke-width="1.5"/>')
        body.append(f'<text x="{x+14:.1f}" y="{y-10:.1f}" fill="#e8e8e8" font-size="13">S{i}</text>')
        body.append(f'<line x1="{CX}" y1="{CY}" x2="{x:.1f}" y2="{y:.1f}" stroke="#4af" '
                    f'stroke-width="1" stroke-dasharray="4 3" opacity="0.7"/>')
        body.append(f'<text x="{(CX+x)/2:.1f}" y="{(CY+y)/2 - 6:.1f}" fill="#8cf" font-size="11">'
                    f'{fmt(d)} m</text>')
        rows.append((i, s.get('input', '?'), d, az, gL * gd, gR * gd, itd,
                     'HRTF' if (s.get('ir_l') and s.get('ir_r')) else os.path.basename(s.get('ir', ''))))

    # distance rings
    rings = []
    step = 1.0 if maxd < 6 else 2.0
    r = step
    while r <= maxd + step:
        rr = r * SCALE
        rings.append(f'<circle cx="{CX}" cy="{CY}" r="{rr:.1f}" fill="none" stroke="#2a3a4a" stroke-width="1"/>')
        rings.append(f'<text x="{CX+rr-18:.1f}" y="{CY+4:.1f}" fill="#456" font-size="10">{int(r)}m</text>')
        r += step

    head = (f'<circle cx="{CX}" cy="{CY}" r="16" fill="#f80" opacity="0.25"/>'
            f'<circle cx="{CX}" cy="{CY}" r="8" fill="#f80"/>'
            f'<path d="M {CX-16} {CY-4} a 16 16 0 0 1 32 0" fill="none" stroke="#f80" stroke-width="2"/>'
            f'<text x="{CX-24}" y="{CY+34}" fill="#f80" font-size="12">listener</text>')

    table = ['<g font-family="monospace" font-size="12" fill="#ddd">']
    hdr = ['#', 'source', 'dist', 'az°', 'gL', 'gR', 'ITD ms', 'IR']
    xs = [610, 630, 700, 750, 795, 830, 860, 610]
    for c, (h, x) in enumerate(zip(hdr, xs)):
        y = 30 if c < 7 else 50
        if c == 7:
            table.append(f'<text x="{x}" y="50" fill="#888">IR</text>')
        else:
            table.append(f'<text x="{x}" y="30" fill="#888">{h}</text>')
    for r_i, (i, name, d, az, gL, gR, itd, ir) in enumerate(rows):
        y = 54 + r_i * 20
        table.append(f'<text x="610" y="{y}">{i}</text>')
        table.append(f'<text x="630" y="{y}">{name[:10]}</text>')
        table.append(f'<text x="700" y="{y}">{fmt(d)}</text>')
        table.append(f'<text x="750" y="{y}">{fmt(az,0)}</text>')
        table.append(f'<text x="795" y="{y}">{fmt(gL)}</text>')
        table.append(f'<text x="830" y="{y}">{fmt(gR)}</text>')
        table.append(f'<text x="860" y="{y}">{fmt(itd)}</text>')
        table.append(f'<text x="610" y="{y+11}" fill="#777">{ir[:26]}</text>')
    table.append('</g>')

    svg = f'''<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}">
<rect width="100%" height="100%" fill="#0d1117"/>
<text x="20" y="28" fill="#e6edf3" font-family="sans-serif" font-size="18">GPU Reverb — 3D scene map</text>
<text x="20" y="48" fill="#8b949e" font-family="sans-serif" font-size="12">x → right, y → forward; rings = distance from listener</text>
{''.join(rings)}
{head}
{''.join(body)}
{''.join(table)}
</svg>'''
    open(out, 'w').write(svg)
    print(f"wrote {out}: {len(sources)} source(s)")
    for (i, name, d, az, gL, gR, itd, ir) in rows:
        print(f"  S{i} {name}: d={fmt(d)} m az={fmt(az,1)}° gL={fmt(gL)} gR={fmt(gR)} ITD={fmt(itd)} ms")
    return 0


if __name__ == '__main__':
    sys.exit(main())
