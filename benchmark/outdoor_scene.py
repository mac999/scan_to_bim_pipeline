# title: synthetic airborne scenes for the outdoor benchmark
# author: taewook kang
# email: laputa99999@gmail.com
# date: 2027.1
# desc: terrain, buildings with flat or gabled roofs and trees sampled as airborne returns.
#       the true building mask, terrain and roof elevations come out on a grid, so footprints,
#       heights and volumes can be scored exactly

import numpy as np
from shapely.geometry import Polygon, box
from shapely import affinity

def terrain_function(family, rng, base):
    if family['terrain'] == 'flat':
        return lambda x, y: base + 0.0 * x
    slope_x, slope_y = family.get('slope', [0.1, 0.06])
    amp, wave = family.get('relief', [2.0, 40.0])
    phase = rng.uniform(0, 2 * np.pi, 2)
    return lambda x, y: (base + slope_x * x + slope_y * y
                         + amp * np.sin(2 * np.pi * x / wave + phase[0]) * np.cos(2 * np.pi * y / wave + phase[1]))

def building_footprint(rng, family, center):
    w, d = rng.uniform(*family['size'], 2)
    poly = box(-w / 2, -d / 2, w / 2, d / 2)
    if rng.random() < family.get('l_shape', 0.3):
        cut = box(0, 0, w / 2, d / 2)
        poly = poly.difference(affinity.translate(cut, w * 0.05, d * 0.05))
    if rng.random() < family.get('courtyard', 0.0) and min(w, d) > 16:
        poly = poly.difference(box(-w / 6, -d / 6, w / 6, d / 6))
    angle = 0.0 if rng.random() < family.get('axis_aligned', 0.0) else rng.uniform(0, 180)
    return affinity.translate(affinity.rotate(poly, angle, origin=(0, 0)), *center), angle, (w, d)

def make_scene(family, seed, extent, grid):
    # family: terrain, buildings, size, height, gable, trees ... see bench_outdoor.json
    rng = np.random.default_rng(seed)
    base = family.get('base_elevation', 100.0)
    terrain = terrain_function(family, rng, base)
    margin = family.get('margin', 6.0)
    buildings, footprints = [], []
    for attempt in range(family['buildings'] * 30):
        if len(buildings) >= family['buildings']:
            break
        center = rng.uniform(margin + 12, extent - margin - 12, 2)
        poly, angle, (w, d) = building_footprint(rng, family, center)
        if not poly.is_valid or any(poly.distance(f) < family.get('gap', 3.0) for f in footprints):
            continue
        if not box(margin, margin, extent - margin, extent - margin).contains(poly):
            continue
        height = rng.uniform(*family['height'])
        gable = rng.uniform(*family['gable']) if rng.random() < family.get('gable_ratio', 0.0) else 0.0
        footprints.append(poly)
        buildings.append({'polygon': poly, 'height': height, 'gable': gable, 'angle': angle,
                          'ridge_half': min(w, d) / 2, 'center': center, 'along_x': w >= d})
    trees = []
    for i in range(family.get('trees', 0)):
        for attempt in range(50):
            c = rng.uniform(margin, extent - margin, 2)
            r = rng.uniform(*family.get('tree_radius', [2.0, 4.0]))
            if all(Polygon(f.exterior).distance(_point(c)) > r + 1.0 for f in footprints):
                trees.append({'center': c, 'radius': r, 'height': rng.uniform(*family.get('tree_height', [5.0, 12.0]))})
                break

    n = int(round(extent / grid))
    centers = (np.arange(n) + 0.5) * grid
    gx, gy = np.meshgrid(centers, centers[::-1])	# row 0 is north, like the raster
    truth = {'terrain': terrain(gx, gy), 'ids': np.zeros((n, n), np.int32), 'roof': None}
    truth['roof'] = truth['terrain'].copy()
    for i, b in enumerate(buildings):
        inside = _contains(b['polygon'], gx, gy)
        b['base'] = float(terrain(*np.asarray(b['polygon'].exterior.coords).T).min())
        truth['ids'][inside] = i + 1
        truth['roof'][inside] = roof_elevation(b, gx[inside], gy[inside])
    truth['mask'] = truth['ids'] > 0
    truth['base'] = np.where(truth['mask'], 0.0, truth['terrain'])
    for i, b in enumerate(buildings):
        truth['base'][truth['ids'] == i + 1] = b['base']
    return {'family': family['name'], 'seed': seed, 'extent': extent, 'grid': grid, 'terrain': terrain,
            'buildings': buildings, 'trees': trees, 'truth': truth}

def _point(c):
    from shapely.geometry import Point
    return Point(*c)

def _contains(poly, x, y):
    from matplotlib.path import Path
    inside = Path(np.asarray(poly.exterior.coords)).contains_points(np.c_[x.ravel(), y.ravel()]).reshape(x.shape)
    for hole in poly.interiors:
        inside &= ~Path(np.asarray(hole.coords)).contains_points(np.c_[x.ravel(), y.ravel()]).reshape(x.shape)
    return inside

def roof_elevation(b, x, y):
    top = b['base'] + b['height']
    if b['gable'] <= 0:
        return np.full(len(x), top)
    # gable ridge along the long side of the building before rotation
    a = np.radians(b['angle'])
    dx, dy = x - b['center'][0], y - b['center'][1]
    across = -dx * np.sin(a) + dy * np.cos(a) if b['along_x'] else dx * np.cos(a) + dy * np.sin(a)
    return top + b['gable'] * (1 - np.clip(np.abs(across) / b['ridge_half'], 0, 1))

def sample_points(scene, density, noise, rng):
    # one return per pulse, from the highest surface. a share of tree pulses reaches the ground
    extent = scene['extent']
    count = int(density * extent * extent)
    x, y = rng.uniform(0, extent, count), rng.uniform(0, extent, count)
    z = scene['terrain'](x, y)
    cls = np.full(count, 2, np.uint8)
    for b in scene['buildings']:
        inside = _contains(b['polygon'], x, y)
        z[inside] = roof_elevation(b, x[inside], y[inside])
        cls[inside] = 6
    for t in scene['trees']:
        d = np.hypot(x - t['center'][0], y - t['center'][1])
        inside = (d < t['radius']) & (rng.random(count) > scene.get('tree_gap', 0.2))
        crown = scene['terrain'](x[inside], y[inside]) + t['height'] * np.sqrt(1 - (d[inside] / t['radius']) ** 2)
        z[inside] = np.maximum(z[inside], crown - rng.uniform(0, 0.3 * t['height'], inside.sum()))
        cls[inside] = 5
    z = z + rng.normal(0, noise, count)
    return np.c_[x, y, z], cls

def corrupt(points, cls, setting, extent, rng):
    keep = np.ones(len(points), bool)
    pts = points.copy()
    if setting.get('retain', 1.0) < 1.0:
        keep &= rng.random(len(pts)) < setting['retain']
    if setting.get('strip', 0.0) > 0:
        width = setting['strip'] * extent
        x0 = rng.uniform(0, extent - width)
        keep &= ~((pts[:, 0] >= x0) & (pts[:, 0] < x0 + width))
    if setting.get('z_noise', 0.0) > 0:
        pts[:, 2] += rng.normal(0, setting['z_noise'], len(pts))
    if setting.get('outliers', 0.0) > 0:
        bad = rng.random(len(pts)) < setting['outliers']
        pts[bad, 2] += rng.uniform(*setting.get('outlier_range', [-15, 30]), bad.sum())
    return pts[keep], cls[keep]

def write_las(fname, points, cls, origin, epsg=None):
    import laspy
    header = laspy.LasHeader(point_format=1, version='1.4')
    header.scales = [0.01, 0.01, 0.01]
    header.offsets = [origin[0], origin[1], 0.0]
    if epsg:
        import pyproj
        header.add_crs(pyproj.CRS.from_epsg(epsg))
    las = laspy.LasData(header)
    las.x, las.y, las.z = points[:, 0] + origin[0], points[:, 1] + origin[1], points[:, 2]
    # no class is written, so a ground filter cannot pick up the true labels. smrf reads single returns only
    las.return_number = np.ones(len(points), np.uint8)
    las.number_of_returns = np.ones(len(points), np.uint8)
    las.write(fname)
    return fname
