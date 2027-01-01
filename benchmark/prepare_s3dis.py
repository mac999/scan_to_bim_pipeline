# title: S3DIS rooms for the indoor benchmark
# author: taewook kang
# email: laputa99999@gmail.com
# date: 2027.1
# desc: converts S3DIS rooms into <room>.npz (xyz, rgb 0-255, label 0-12) under --output.
#       reads torch_geometric .pt files (pos, x with rgb in the first columns or a ply next to it, y),
#       or text files with x y z r g b label per line. the .pt reader needs torch
# usage: python benchmark/prepare_s3dis.py --input <Area_5 folder> --output <cache> [--rooms a b ...] [--voxel 0.02]

import os, glob, argparse
import numpy as np

def read_room(fname):
    ext = os.path.splitext(fname)[1]
    if ext == '.pt':
        import torch
        d = torch.load(fname, weights_only=False)
        xyz = d.pos.numpy().astype(np.float64)
        label = d.y.numpy().astype(np.int64)
        ply = os.path.splitext(fname)[0] + '.ply'
        if os.path.isfile(ply):	# the ply next to the .pt keeps the colors as bytes
            import open3d as o3d
            rgb = np.asarray(o3d.io.read_point_cloud(ply).colors) * 255.0
        else:
            rgb = d.x.numpy()[:, :3]
            rgb = rgb * 255.0 if rgb.max() <= 1.0 else rgb
        return xyz, rgb, label
    arr = np.loadtxt(fname)
    return arr[:, :3], arr[:, 3:6], arr[:, 6].astype(np.int64)

def voxel_sample(xyz, size, seed=0):
    # one random point per voxel, so the benchmark rooms have a similar density
    if size <= 0:
        return np.arange(len(xyz))
    keys = np.floor((xyz - xyz.min(axis=0)) / size).astype(np.int64)
    order = np.random.default_rng(seed).permutation(len(xyz))
    _, first = np.unique(keys[order], axis=0, return_index=True)
    return np.sort(order[first])

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--input', required=True)
    parser.add_argument('--output', required=True)
    parser.add_argument('--rooms', nargs='*', default=None)
    parser.add_argument('--voxel', type=float, default=0.02)
    args = parser.parse_args()

    os.makedirs(args.output, exist_ok=True)
    files = sorted(glob.glob(os.path.join(args.input, '*.pt')) + glob.glob(os.path.join(args.input, '*.txt')))
    for fname in files:
        room = os.path.splitext(os.path.basename(fname))[0]
        if args.rooms and room not in args.rooms:
            continue
        xyz, rgb, label = read_room(fname)
        keep = voxel_sample(xyz, args.voxel)
        np.savez_compressed(os.path.join(args.output, room + '.npz'), xyz=xyz[keep].astype(np.float32),
                            rgb=np.clip(rgb[keep], 0, 255).astype(np.uint8), label=label[keep].astype(np.int8))
        print(f'{room}: {len(xyz)} -> {len(keep)} points')

if __name__ == '__main__':
    main()
