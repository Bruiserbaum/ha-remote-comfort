"""Draw the Remote Comfort icon: a warm-to-cool house with a thermometer."""
# Usage: python tools/make_icon.py custom_components/remote_comfort/brand   (needs Pillow)
import sys
from PIL import Image, ImageDraw

S = 2048  # supersampled canvas
out_dir = sys.argv[1]

def sc(v):  # design coordinates are on a 1024 grid
    return int(v * S / 1024)

# House mask (roof + body, rounded)
mask = Image.new("L", (S, S), 0)
m = ImageDraw.Draw(mask)
m.polygon([(sc(512), sc(70)), (sc(70), sc(480)), (sc(954), sc(480))], fill=255)
m.rounded_rectangle([sc(170), sc(400), sc(854), sc(950)], radius=sc(70), fill=255)
# soften the roof tips
m.rounded_rectangle([sc(60), sc(430), sc(964), sc(500)], radius=sc(35), fill=255)

# Diagonal warm -> cool gradient
grad = Image.new("RGB", (S, S))
warm, mid, cool = (255, 152, 32), (214, 64, 140), (33, 120, 235)
px = grad.load()
for y in range(S):
    for x in range(0, S):
        t = min(1.0, max(0.0, (x * 0.8 + y * 0.2) / S))
        if t < 0.5:
            a, b, k = warm, mid, t / 0.5
        else:
            a, b, k = mid, cool, (t - 0.5) / 0.5
        px[x, y] = tuple(int(a[i] + (b[i] - a[i]) * k) for i in range(3))

icon = Image.new("RGBA", (S, S), (0, 0, 0, 0))
icon.paste(grad, (0, 0), mask)

d = ImageDraw.Draw(icon)
white = (255, 255, 255, 255)
ink = (22, 40, 64, 255)
# Thermometer: stem + bulb
d.rounded_rectangle([sc(452), sc(330), sc(572), sc(760)], radius=sc(60), fill=white)
d.ellipse([sc(392), sc(690), sc(632), sc(930)], fill=white)
# Mercury
d.rounded_rectangle([sc(490), sc(470), sc(534), sc(780)], radius=sc(22), fill=ink)
d.ellipse([sc(442), sc(740), sc(582), sc(880)], fill=ink)
# Ticks
for y in (420, 500, 580, 660):
    d.rounded_rectangle([sc(600), sc(y - 12), sc(680), sc(y + 12)], radius=sc(12), fill=white)

for size, name in ((256, "icon.png"), (512, "icon@2x.png")):
    icon.resize((size, size), Image.LANCZOS).save(f"{out_dir}/{name}", optimize=True)
print("ok")
