"""Versioned color categories for teaching conditions, never device control."""
from colorsys import rgb_to_hsv


COLOR_MATCHING = {
    'version': 1,
    'saturation_min': 0.2,
    'colors': [
        {'id': 'red', 'label': '红色', 'swatch': '#ff0000', 'hue_ranges': [[345, 360], [0, 15]]},
        {'id': 'orange', 'label': '橙色', 'swatch': '#ff8000', 'hue_ranges': [[15, 45]]},
        {'id': 'yellow', 'label': '黄色', 'swatch': '#ffff00', 'hue_ranges': [[45, 75]]},
        {'id': 'green', 'label': '绿色', 'swatch': '#00ff00', 'hue_ranges': [[75, 165]]},
        {'id': 'cyan', 'label': '青色', 'swatch': '#00ffff', 'hue_ranges': [[165, 195]]},
        {'id': 'blue', 'label': '蓝色', 'swatch': '#0000ff', 'hue_ranges': [[195, 255]]},
        {'id': 'purple', 'label': '紫色', 'swatch': '#ff00ff', 'hue_ranges': [[255, 345]]},
        {'id': 'white', 'label': '白色', 'swatch': '#ffffff', 'hue_ranges': []},
    ],
}
COLOR_IDS = frozenset(item['id'] for item in COLOR_MATCHING['colors'])


def color_category(rgb):
    """Classify confirmed 8-bit RGB; black/missing/invalid evidence is unknown.

    Hue intervals are left-inclusive and right-exclusive. Value and the
    device's independent brightness do not restrict a color condition.
    """
    if not isinstance(rgb, dict):
        return None
    channels = [rgb.get(key) for key in ('r', 'g', 'b')]
    if any(type(value) is not int or not 0 <= value <= 255 for value in channels):
        return None
    if not max(channels):
        return None
    hue, _, _ = rgb_to_hsv(*(value / 255 for value in channels))
    # Compute saturation from integer channels so the exact 20% boundary is
    # not rounded below its threshold by normalization (e.g. 255,204,204).
    saturation = (max(channels) - min(channels)) / max(channels)
    if saturation < COLOR_MATCHING['saturation_min']:
        return 'white'
    hue *= 360
    return next((item['id'] for item in COLOR_MATCHING['colors']
                 if any(low <= hue < high for low, high in item['hue_ranges'])), None)
