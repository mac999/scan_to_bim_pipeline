# title: synthetic rooms for the indoor benchmark
# author: taewook kang
# email: laputa99999@gmail.com
# date: 2027.1
# desc: two rooms side by side, split by a partition, with tables and cabinets. the inner faces of the
#       outer walls of both rooms lie in one plane with the partition between them, which a plane fit
#       alone takes as one segment. every point has a class and a surface instance

import numpy as np

CLASS = {'ceiling': 0, 'floor': 1, 'wall': 2, 'table': 7, 'bookcase': 10}

def surface(rng, origin, u, v, spacing, noise):
    origin, u, v = (np.asarray(a, float) for a in (origin, u, v))
    nu = max(2, int(np.linalg.norm(u) / spacing))
    nv = max(2, int(np.linalg.norm(v) / spacing))
    a, b = rng.random(nu * nv), rng.random(nu * nv)
    normal = np.cross(u, v)
    normal /= np.linalg.norm(normal)
    return origin + a[:, None] * u + b[:, None] * v + rng.normal(0, noise, (nu * nv, 1)) * normal

def box_surfaces(origin, size):
    # the five visible faces of a box standing on the floor
    x, y, z = origin
    w, d, h = size
    return [((x, y, z + h), (w, 0, 0), (0, d, 0)),
            ((x, y, z), (w, 0, 0), (0, 0, h)), ((x, y + d, z), (w, 0, 0), (0, 0, h)),
            ((x, y, z), (0, d, 0), (0, 0, h)), ((x + w, y, z), (0, d, 0), (0, 0, h))]

def make_room_pair(seed, conf):
    rng = np.random.default_rng(seed)
    width = rng.uniform(*conf['room_width'])	# each room, along x
    depth = rng.uniform(*conf['room_depth'])
    height = rng.uniform(*conf['room_height'])
    t = conf['partition']
    spacing, noise = conf['spacing'], conf['noise']
    parts = []	# (origin, u, v, class name)
    for k, x0 in enumerate([0.0, width + t]):
        parts += [((x0, 0, 0), (width, 0, 0), (0, depth, 0), 'floor'),
                  ((x0, 0, height), (width, 0, 0), (0, depth, 0), 'ceiling'),
                  ((x0, 0, 0), (width, 0, 0), (0, 0, height), 'wall'),	# outer wall y=0, coplanar in both rooms
                  ((x0, depth, 0), (width, 0, 0), (0, 0, height), 'wall')]	# outer wall y=depth, coplanar too
        parts.append(((x0, 0, 0), (0, depth, 0), (0, 0, height), 'wall') if k == 0 else
                     ((x0 + width, 0, 0), (0, depth, 0), (0, 0, height), 'wall'))
        parts.append(((x0 + width, 0, 0), (0, depth, 0), (0, 0, height), 'wall') if k == 0 else
                     ((x0, 0, 0), (0, depth, 0), (0, 0, height), 'wall'))	# the two faces of the partition
        for i in range(rng.integers(*conf['tables'])):
            size = (rng.uniform(1.2, 2.0), rng.uniform(0.7, 1.0), conf['table_height'])
            at = (x0 + rng.uniform(0.5, width - size[0] - 0.5), rng.uniform(0.8, depth - size[1] - 0.8), 0)
            parts.append(((at[0], at[1], at[2] + size[2]), (size[0], 0, 0), (0, size[1], 0), 'table'))
        if rng.random() < conf['cabinet_ratio']:
            size = (rng.uniform(0.8, 1.6), 0.4, rng.uniform(1.0, 1.8))
            at = (x0 + rng.uniform(0.3, width - size[0] - 0.3), depth - size[1] - 0.05, 0)
            parts += [(o, u, v, 'bookcase') for o, u, v in box_surfaces(at, size)]
    points, labels, instances = [], [], []
    for i, (o, u, v, name) in enumerate(parts):
        p = surface(rng, o, u, v, spacing, noise)
        points.append(p)
        labels.append(np.full(len(p), CLASS[name]))
        instances.append(np.full(len(p), i))
    return np.vstack(points), np.concatenate(labels), np.concatenate(instances)
