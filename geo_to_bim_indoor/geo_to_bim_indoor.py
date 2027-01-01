# name: geo to obj
# programmer: taewook kang (laputa99999@gmail.com)
# date: 2022.3.
# desc: if alpha = 0 then convex. if alpha = 2.0 then concave. if alpha = 3.5 then loss shape  
# ref: https://pypi.org/project/alphashape/

import os, sys, argparse, alphashape, json, glob, time
import numpy as np
import matplotlib.pyplot as plt
import open3d as o3d
from scipy.spatial import ConvexHull

lib_path = os.path.dirname(os.path.abspath(__file__)) + "/../lib"
sys.path.append(lib_path)    
import scan_to_bim_lib
import plane_polygon

sys.path.insert(0, os.path.dirname(os.getcwd()))

args = None
room_range = None   # (floor z, ceiling z) for horizontal_rule relative. either can be None
point_labels = None   # (kd tree, class name per point) of the labeled cloud from pcd_to_seg_ml

def is_vertical(angle):
    return np.deg2rad(args.wall_min_angle) <= angle <= np.deg2rad(args.wall_max_angle)

def get_obj_type(poly):
    # rule. DL.
    label = 'none'

    normal = scan_to_bim_lib.get_normal_vector(poly)
    angle = scan_to_bim_lib.get_angle_between_vector(normal, base = [0, 0, 1])
    centroid = np.mean(poly, axis=0)

    params = {}
    if is_vertical(angle):
        label = 'wall'
        params = {'height': args.wall_height}
    elif args.horizontal_rule == 'relative' and room_range is not None:
        # level surfaces between floor and ceiling (tables, shelves, sills) are not slabs
        floor_z, ceiling_z = room_range
        if floor_z is not None and abs(centroid[2] - floor_z) <= args.floor_band:
            label = 'floor'
        elif ceiling_z is not None and abs(centroid[2] - ceiling_z) <= args.ceiling_band:
            label = 'ceiling'
        else:
            label = 'other'
    else:
        if centroid[2] < args.floor_max_height:   # z coordinate is the height axis
            label = 'floor'
        else:
            label = 'ceiling'

    return label, params

def get_room_range(files):
    # the floor is the lowest wide level segment, the ceiling the highest. wide means at least
    # slab_min_area_ratio of the widest level segment, so desks or shelves sharing one plane do not count.
    # the highest points are no ceiling level: walls often reach above a suspended ceiling
    level = []
    for f in files:
        p = np.asarray(o3d.io.read_point_cloud(f).points)
        if len(p) < 3:
            continue
        angle = scan_to_bim_lib.get_angle_between_vector(scan_to_bim_lib.get_normal_vector(p), base=[0, 0, 1])
        if is_vertical(angle):
            continue
        try:
            area = ConvexHull(p[:, :2]).volume   # the volume of a 2d hull is its area
        except Exception:
            continue
        level.append((float(np.median(p[:, 2])), area))
    if not level:
        return None, None
    widest = max(a for z, a in level)
    wide = sorted(z for z, a in level if a >= args.slab_min_area_ratio * widest)
    floor_z, ceiling_z = wide[0], wide[-1]
    if len(wide) == 1 or ceiling_z - floor_z < args.min_room_height:
        # one slab only. it is the floor if it lies in the lower half of all points
        z = np.concatenate([np.asarray(o3d.io.read_point_cloud(f).points)[:, 2] for f in files])
        middle = (np.percentile(z, args.room_percentile) + np.percentile(z, 100 - args.room_percentile)) / 2
        return (floor_z, None) if floor_z < middle else (None, ceiling_z)
    return floor_z, ceiling_z

def load_point_labels(fname):
    # class names are taken from the pcd_to_seg_ml log next to the cloud, or from --label_names
    import laspy
    from scipy.spatial import cKDTree
    las = laspy.read(fname)
    names = json.loads(args.label_names) if args.label_names else None
    log_file = os.path.splitext(fname)[0] + '_log.json'
    if names is None and os.path.isfile(log_file):
        with open(log_file) as f:
            names = json.load(f).get('class_names')
    if names is None:
        raise ValueError(f'class names of {fname} are unknown. give --label_names')
    with open(module_path(args.label_map)) as f:
        label_map = json.load(f)
    classes = np.asarray([label_map.get(n, 'other') for n in names] + ['other'])
    ids = np.clip(np.asarray(las.classification, dtype=np.int64), 0, len(names))
    print(f'{len(ids)} labeled points from {fname}')
    return cKDTree(np.c_[las.x, las.y, las.z]), classes[ids]

def module_path(path):
    # a relative label map is taken from this module
    return path if os.path.isabs(path) else os.path.join(os.path.dirname(os.path.abspath(__file__)), path)

def get_ml_label(points, angle):
    # majority of the labeled points near the segment. the label must fit the orientation of the plane,
    # a vertical segment is never a floor. returns (label, share) or (None, share) to keep the rule
    tree, classes = point_labels
    step = max(1, len(points) // args.label_samples)
    dist, index = tree.query(points[::step], distance_upper_bound=args.label_distance)
    near = np.isfinite(dist)
    if near.sum() == 0:
        return None, 0.0
    names, counts = np.unique(classes[index[near]], return_counts=True)
    best = names[np.argmax(counts)]
    share = counts.max() / near.sum()
    if share < args.label_min_ratio:
        return None, float(share)
    if (best == 'wall') != is_vertical(angle) and best != 'other':
        return None, float(share)
    return str(best), float(share)

def get_alpha_shape(input_poly, ratio):
    alpha_shape = alphashape.alphashape(input_poly, ratio) # indoor detail convex polygon = 0.7 # convex - concave hull
    # print('*alpha shape')
    # print(alpha_shape)

    poly = []
    alpha_type = str(type(alpha_shape))
    print(alpha_type)
    if alpha_type.find('Trimesh') > 0:  # if 3D mesh model
        poly = [list(v) for v in alpha_shape.vertices]
        if args is not None and args.log_view:
            plt.figure()
            ax = plt.axes(projection='3d')
            ax.plot_trisurf(*zip(*alpha_shape.vertices), triangles=alpha_shape.faces)
            plt.show()
    elif alpha_type.find('MultiPolygon') > 0:  # if 2D multi polygon model
        multipoly = list(alpha_shape.geoms)    # fixed for shapely 2.0.0
        poly = None
        for p in multipoly:
            if poly is None:
                poly = list(p.exterior.coords)
            elif len(poly) < len(p.exterior.coords):
                poly = list(p.exterior.coords)
    elif hasattr(alpha_shape, 'exterior'):
        poly = list(alpha_shape.exterior.coords)  # if 2D polygon model
    else:
        poly = list(alpha_shape.coords)   # points on one line give a line string or a point
    return poly

def save_data(outfilename, shp, plane3d, obb):
    fpath = outfilename + '.json'
    scan_to_bim_lib.save_json(fpath, shp) # Bug. alpha_shape shapely Polygon. https://geojson.io/#map=2/20.0/0.0

    fpath = outfilename + '_obb.json'
    scan_to_bim_lib.save_json(fpath, obb) 

    fpath = outfilename + '_plane_3d.xyz'
    scan_to_bim_lib.save_pcd(fpath, plane3d)

def save_mesh_data(fname, plane3d):
    # inner normal vector
    # 3, 2
    # 0, 1
    vertex_N = 8
    vertices = o3d.utility.Vector3dVector(np.array(plane3d))
    triangles = o3d.utility.Vector3iVector(np.array([[0, 2, 1], [2, 4, 1]])) # np.array([[0, 3, 1], [1, 3, 2]]))
    mesh3 = o3d.geometry.TriangleMesh(vertices, triangles)
    mesh3.vertex_colors = o3d.utility.Vector3dVector(np.random.uniform(0, 1, size=(vertex_N, 3)))
    mesh3.compute_vertex_normals()
    o3d.io.write_triangle_mesh(fname + '_plane_3d.ply', mesh3)  

    # mesh test
    '''mesh1 = o3d.geometry.TriangleMesh.create_cylinder()
    mesh1.compute_vertex_normals()
    o3d.io.write_triangle_mesh(fname + '_plane_3d_1.ply', mesh1)    

    mesh2 = o3d.geometry.TriangleMesh.create_cylinder()
    mesh2.compute_vertex_normals()
    mesh2.translate([0.5, 0, 0.2]) 
    o3d.io.write_triangle_mesh(fname + '_plane_3d_2.ply', mesh2)   '''

def show_data(shp, plane3d, obb):
    '''
    fig = plt.figure()
    ax = plt.axes(projection='3d')

    ax.scatter(shp[:,0], shp[:,1], shp[:,2], c="red")
    ax.plot(plane3d[:,0], plane3d[:,1], plane3d[:,2])
    ax.scatter(obb[:,0], obb[:,1], obb[:,2], c="green")
    ax.set_xlim(-40, 40)
    ax.set_ylim(-40, 40)
    ax.set_zlim(-40, 40)

    plt.show()
    '''

def get_box_mesh(obb, min_thickness):
    # a segment projected on its plane gives a flat box. give it a thickness so the element is a solid
    extent = np.maximum(np.asarray(obb.extent), min_thickness)
    box = o3d.geometry.OrientedBoundingBox(obb.center, obb.R, extent)
    vertices = np.asarray(box.get_box_points())
    faces = ConvexHull(vertices).simplices
    return [tuple(float(c) for c in v) for v in vertices], [tuple(int(i) for i in f) for f in faces]

def assign_product(usecase, ifc, product, **kwargs):
    # ifcopenshell 0.8 takes a list of products, 0.7 a single product
    from ifcopenshell.api import run
    try:
        return run(usecase, ifc, products=[product], **kwargs)
    except TypeError:
        return run(usecase, ifc, product=product, **kwargs)

IFC_CLASS = {'wall': ('IfcWall', None), 'floor': ('IfcSlab', 'FLOOR'), 'ceiling': ('IfcCovering', 'CEILING')}

def save_ifc(fname, labels, obbs, meshes=None):
    import ifcopenshell, ifcopenshell.api
    run = ifcopenshell.api.run

    ifc = run("project.create_file")
    project = run("root.create_entity", ifc, ifc_class="IfcProject", name=args.project_name)
    run("unit.assign_unit", ifc, length={"is_metric": True, "raw": "METERS"})
    model = run("context.add_context", ifc, context_type="Model")
    body = run("context.add_context", ifc, context_type="Model", context_identifier="Body", target_view="MODEL_VIEW", parent=model)

    site = run("root.create_entity", ifc, ifc_class="IfcSite", name=args.site_name)
    building = run("root.create_entity", ifc, ifc_class="IfcBuilding", name=args.building_name)
    storey = run("root.create_entity", ifc, ifc_class="IfcBuildingStorey", name=args.storey_name)
    assign_product("aggregate.assign_object", ifc, product=site, relating_object=project)
    assign_product("aggregate.assign_object", ifc, product=building, relating_object=site)
    assign_product("aggregate.assign_object", ifc, product=storey, relating_object=building)

    count = 0
    for index, (label, obb) in enumerate(zip(labels, obbs)):
        if label not in IFC_CLASS:
            continue
        ifc_class, predefined_type = IFC_CLASS[label]
        element = run("root.create_entity", ifc, ifc_class=ifc_class, name=f'{label} {index}', predefined_type=predefined_type)
        if meshes and meshes[index]:
            vertices, faces = meshes[index]
        else:
            vertices, faces = get_box_mesh(obb, args.element_thickness)
        representation = run("geometry.add_mesh_representation", ifc, context=body, vertices=[vertices], faces=[faces])
        run("geometry.assign_representation", ifc, product=element, representation=representation)
        run("geometry.edit_object_placement", ifc, product=element, matrix=np.eye(4))   # the mesh is in world coordinates
        assign_product("spatial.assign_container", ifc, product=element, relating_structure=storey)
        count += 1

    ifc.write(fname)
    print(f'{count} elements saved to {fname}')

def geo_to_obj(infile, outfilename):
    pcd = o3d.io.read_point_cloud(infile)
    poly = np.asarray(pcd.points)
    label, params = get_obj_type(poly)    
    rule_label, ml_label, share = label, None, 0.0
    if point_labels is not None:
        angle = scan_to_bim_lib.get_angle_between_vector(scan_to_bim_lib.get_normal_vector(poly), base=[0, 0, 1])
        ml_label, share = get_ml_label(poly, angle)
        if ml_label is not None:
            label = ml_label
    record = {'file': os.path.basename(infile), 'points': len(poly), 'centroid_z': round(float(poly[:, 2].mean()), 3),
              'rule_label': rule_label, 'ml_label': ml_label, 'ml_share': round(share, 3), 'label': label}

    bound2d = get_alpha_shape(poly, args.alpha)
    bound3d = np.asarray(bound2d)
    try:
        obb = o3d.geometry.OrientedBoundingBox.create_from_points(pcd.points)
    except RuntimeError:   # points exactly on a plane, as pcd_to_seg projects them, are a flat hull for qhull
        obb = o3d.geometry.OrientedBoundingBox.create_from_points(pcd.points, robust=True)
    box3d = obb.get_box_points()
    plane3d = np.asarray(box3d)
    obb3d = np.asarray(box3d)

    # show
    show_data(bound3d, plane3d, obb3d)

    # save file
    save_data(outfilename + "_" + label, bound3d, plane3d, obb3d)

    # save mesh file
    save_mesh_data(outfilename + "_" + label, plane3d)

    return label, plane3d, obb, record

def save_polygon_data(outfilename, ring):
    ring = [[float(c) for c in p] for p in ring]
    with open(outfilename + '_polygon.json', 'w') as f:
        json.dump({'type': 'Polygon', 'coordinates': [ring + ring[:1]]}, f)

def save_polygon_mesh(fname, rings, labels):
    colors = {'wall': [0.30, 0.47, 0.66], 'floor': [0.61, 0.46, 0.37], 'ceiling': [0.89, 0.34, 0.34]}
    mesh = o3d.geometry.TriangleMesh()
    for ring, label in zip(rings, labels):
        if ring is None:
            continue
        part = o3d.geometry.TriangleMesh(o3d.utility.Vector3dVector(ring[0]), o3d.utility.Vector3iVector(ring[1]))
        part.paint_uniform_color(colors.get(label, [0.5, 0.5, 0.5]))
        mesh += part
    mesh.compute_vertex_normals()
    o3d.io.write_triangle_mesh(fname, mesh)

def snap_corners(files, outfilenames, labels):
    # fit a plane to each segment and extend or trim its outline to the planes next to it,
    # so that neighbouring elements meet at shared edges
    segments = [np.asarray(o3d.io.read_point_cloud(f).points) for f in files]
    planes, polys, edges = plane_polygon.plane_polygons(segments, args.corner_buffer, args.corner_min_angle,
                                                        args.axis_snap_angle, args.alpha, args.polygon_tolerance,
                                                        args.corner_reach)
    print(f'{len(edges)} shared edges between {len(planes)} planes')

    center = np.mean([s.mean(axis=0) for s in segments], axis=0)
    meshes, faces = [], []
    for outfilename, label, plane, poly in zip(outfilenames, labels, planes, polys):
        if poly is None:
            meshes.append(None)
            faces.append(None)
            continue
        ring = plane_polygon.ring_3d(plane, poly)
        save_polygon_data(outfilename + '_' + label, ring)
        meshes.append(plane_polygon.prism(plane, poly, args.element_thickness, plane.origin - center))
        ring2d = np.asarray(poly.exterior.coords)[:-1]
        faces.append((ring, plane_polygon.triangulate(ring2d)))

    save_polygon_mesh(args.output + '_polygon.ply', faces, labels)
    return meshes

def str2bool(value):    # argparse's type=bool treats any non-empty string like 'false' as True
    return str(value).strip().lower() in ('true', '1', 'yes', 'on')

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--input', type=str, required=True)
    parser.add_argument('--output', type=str, required=True)
    parser.add_argument("--wall_min_angle", type=float, default=30.0, required=True)
    parser.add_argument("--wall_max_angle", type=float, default=150.0, required=True)
    parser.add_argument("--wall_height", type=float, default=3.5, required=True)
    parser.add_argument("--floor_max_height", type=float, default=0.5, required=True)
    parser.add_argument('--log_view', type=str2bool, default=False, required=False)
    parser.add_argument('--alpha', type=float, default=0.0, required=False)   # alpha shape of the segment boundary. 0 gives the convex hull
    parser.add_argument('--output_ifc', type=str2bool, default=True, required=False)
    parser.add_argument('--element_thickness', type=float, default=0.2, required=False)   # minimum thickness of a wall, slab or covering in meters
    parser.add_argument('--corner_buffer', type=float, default=0.0, required=False)   # max gap in meters closed between neighbouring planes. 0 keeps the box per segment
    parser.add_argument('--corner_min_angle', type=float, default=30.0, required=False)   # planes closer in angle than this do not share an edge
    parser.add_argument('--axis_snap_angle', type=float, default=10.0, required=False)   # nearly level or vertical planes are made exactly level or vertical
    parser.add_argument('--polygon_tolerance', type=float, default=0.05, required=False)   # outline simplification in meters
    parser.add_argument('--corner_reach', type=float, default=1.0, required=False)   # how far in meters a corner is filled out to the meeting point of two edges
    parser.add_argument('--project_name', type=str, default='Scan to BIM project', required=False)
    parser.add_argument('--site_name', type=str, default='My Site', required=False)
    parser.add_argument('--building_name', type=str, default='My Building', required=False)
    parser.add_argument('--storey_name', type=str, default='My Storey', required=False)
    # absolute is the original rule: a level segment below floor_max_height is a floor, any other a ceiling.
    # relative: near the level of the widest low segment a floor, near the widest high one a ceiling,
    # other level segments are other and not exported
    parser.add_argument('--horizontal_rule', type=str, default='absolute', choices=['absolute', 'relative'], required=False)
    parser.add_argument('--floor_band', type=float, default=0.3, required=False)   # meters from the floor level
    parser.add_argument('--ceiling_band', type=float, default=0.3, required=False)   # meters from the ceiling level
    parser.add_argument('--room_percentile', type=float, default=1.0, required=False)   # lowest and highest points left out when halving the room
    parser.add_argument('--slab_min_area_ratio', type=float, default=0.3, required=False)   # of the widest level segment, for floor and ceiling
    parser.add_argument('--min_room_height', type=float, default=1.8, required=False)   # meters between floor and ceiling
    # point classes from pcd_to_seg_ml. e.g. "$output_path/pcd_to_seg_ml/pcd_to_seg_ml.las" from an earlier pipeline run
    parser.add_argument('--label_cloud', type=str, default='', required=False)
    parser.add_argument('--label_names', type=str, default='', required=False)   # json list of class names by id, when there is no log
    parser.add_argument('--label_map', type=str, default='label_map.json', required=False)   # class name to wall, floor, ceiling or other
    parser.add_argument('--label_distance', type=float, default=0.15, required=False)   # meters from a segment point to a labeled point
    parser.add_argument('--label_min_ratio', type=float, default=0.5, required=False)   # share of the majority class to replace the rule
    parser.add_argument('--label_samples', type=int, default=2000, required=False)   # segment points looked up per segment

    global args, room_range, point_labels
    args = parser.parse_args() # ["--input", "/home/ktw/Projects/pcd_pl/output/seg_to_geo", "--output", "/home/ktw/Projects/pcd_pl/output/geo_to_obj"])
    start = time.time()

    files = glob.glob(args.input + "*.pcd")
    print(files)
    if args.horizontal_rule == 'relative' and files:
        room_range = get_room_range(files)
        print(f'floor {room_range[0]}, ceiling {room_range[1]}')
    if args.label_cloud:
        point_labels = load_point_labels(args.label_cloud)

    labels, plane3ds, obbs, outfilenames, records = [], [], [], [], []
    for index, infile in enumerate(files):
        outfilename = scan_to_bim_lib.get_pcd_index_filepath(args.output, infile)
        outfilename, ext = os.path.splitext(outfilename)

        label, plane3d, obb, record = geo_to_obj(infile, outfilename)
        outfilenames.append(outfilename)
        labels.append(label)
        plane3ds.append(plane3d)
        obbs.append(obb)
        records.append(record)

    meshes = None
    if args.corner_buffer > 0 and len(files):
        meshes = snap_corners(files, outfilenames, labels)

    if args.output_ifc and len(obbs):
        save_ifc(args.output + '.ifc', labels, obbs, meshes)

    counts = {l: labels.count(l) for l in sorted(set(labels))}
    log = {'stage': 'geo_to_bim_indoor', 'parameters': vars(args), 'segments': len(files), 'labels': counts,
           'ifc_elements': sum(n for l, n in counts.items() if l in IFC_CLASS),
           'room_range': room_range, 'seconds': round(time.time() - start, 2), 'segment_list': records}
    with open(args.output + '_log.json', 'w') as f:
        json.dump(log, f, indent=1)

if __name__ == '__main__':
    main()

