# title: dtm_to_geo for scan to BIM
# author: taewook kang
# version: 1.0.0
# email: laputa99999@gmail.com
# date: 
# 2022.6. init version
# 2023.12. refactoring.
# 2024.2. update
# 2027.1. extraction by height above ground, robust base and roof elevations, stage log
#
import sys, os, glob, csv, json, argparse, time, cv2
import numpy as np
from scipy import ndimage
import geopandas as gpd
import osgeo.ogr as ogr
import pyvista as pv
from shapely.geometry import Polygon
from shapely.geometry import MultiPolygon
from osgeo import gdal, osr
import matplotlib.pyplot as plt

lib_path = os.path.dirname(os.path.abspath(__file__)) + "/../lib"
sys.path.append(lib_path)    
import scan_to_bim_lib

# global variables
args = None

# global functions
def convert_tiff_png(inputfname, outputfname):
	options_list = [
		'-ot Byte',
		'-of png',
		'-b 1',
		'-scale'
	]           

	options_string = " ".join(options_list)
		
	gdal.Translate(
		outputfname,
		inputfname,
		options=options_string
	)

def save_elevation_data(infile, outfile):
	gdal.UseExceptions()

	ds = gdal.Open(infile)
	band = ds.GetRasterBand(1)
	elevation = band.ReadAsArray()

	print(elevation.shape)
	print(elevation)

	np.save(outfile, elevation)

def save_transform_project_data(infile, outfile):
	# save dtm crs metadata
	dtm = gdal.Open(infile)
	if dtm is None:
		return "", "", None, None, ""

	tm = dtm.GetGeoTransform()  # https://gdal.org/tutorials/geotransforms_tut.html
	print(tm)
	json_data = {
		"x": tm[0], 
		"pixel_width": tm[1],
		"row_rotation": tm[2],
		"y": tm[3],
		"col_rotation": tm[4],
		"pixel_height": tm[5]
	}

	transform_json_file = outfile + "_transform.json"
	with open(transform_json_file, 'w') as f:
		json.dump(json_data, f)

	proj_data = dtm.GetProjectionRef()
	proj = osr.SpatialReference(wkt=proj_data)
	proj = proj.GetAttrValue('AUTHORITY',1)
	print(proj_data)
	projection_file = outfile + "_projection.txt"
	with open(projection_file, 'w') as f:
		f.write(proj_data)
	del dtm

	return transform_json_file, projection_file, tm, proj, proj_data

def save_shp(out_fname, polygons, transform_json_file, proj):
	try:
		tm = []
		with open(transform_json_file, 'r') as f:
			data = json.load(f)
			for v in data:
				tm.append(data[v])

		# https://gis.stackexchange.com/questions/392515/create-a-shapefile-from-geometry-with-ogr
		# https://gis.stackexchange.com/questions/264618/reprojecting-and-saving-shapefile-in-gdal
		shapes = []    
		for i in range(len(polygons)):
			polygon = polygons[i]

			if isinstance(polygon, MultiPolygon):
				max_p = None
				for p in polygon.geoms:    # fixed for shapely 2.0.0
					if max_p is None:
						max_p = p
					if max_p.area < p.area:
						max_p = p
				polygon = max_p

			x, y = polygon.exterior.coords.xy

			coords = np.array([x, y])
			points_2d = coords.T  # shape (N, 2)
			for p in points_2d: 
				p[0] = p[0] * tm[1] + tm[0]    # points_3d[0] = points_3d[0] + tm[0] # + Xpixel * (1.0 / tm[1]) + Yline * tm[2]
				p[1] = p[1] * tm[5] + tm[3]    # points_3d[1] = points_3d[1] + tm[3] # + Xpixel * (1.0 / tm[1]) + Yline * tm[5]
			points_3d = np.pad(points_2d, [(0, 0), (0, 1)])  # shape (N, 3)

			line_string = ogr.Geometry(ogr.wkbLinearRing)   # https://pcjericks.github.io/py-gdalogr-cookbook/geometry.html

			for p in points_3d:
				line_string.AddPoint(p[0], p[1])    
			shapes.append(line_string)
				
		driver = ogr.GetDriverByName("ESRI Shapefile")    # ("GTiff")  # ("HFA") # Get a handler to a driver
		dataset_out = driver.CreateDataSource(out_fname)

		ref = None	# a raster without crs still gives footprints, in its own coordinates
		if proj:
			ref = osr.SpatialReference()
			ref.ImportFromEPSG(int(proj))    # 25832

		layer = dataset_out.CreateLayer("data", ref, ogr.wkbPolygon)

		id_field = ogr.FieldDefn("id", ogr.OFTInteger)
		layer.CreateField(id_field)
		# elev_field = ogr.FieldDefn("Elevation", ogr.OFSTFloat32)
		# layer.CreateField(elev_field)

		featureDefn = layer.GetLayerDefn()
		# Create the feature and set values    
		for index, s in enumerate(shapes):
			poly = ogr.Geometry(ogr.wkbPolygon) 
			poly.AddGeometry(s)

			feature = ogr.Feature(featureDefn)
			feature.SetGeometry(poly)
			feature.SetField("id", index)
			# feature.SetField("Elevation", 11.0)
			layer.CreateFeature(feature)

			feature = None
		dataset_out = None

	except BaseException as err:
		print(err)    

def get_elevation_from_area(elev_map, poly):
	try:
		# stat = zonal_stats(vectors = poly, raster = tif_file, stats='mean')

		if isinstance(poly, MultiPolygon):
			max_p = None
			polys = list(poly.geoms)    # fixed for shapely 2.0.0
			for p in polys:
				if max_p == None:
					max_p = p
				if max_p.area < p.area:
					max_p = p
			poly = max_p

		t = 0.0
		max_height = 0.0
		x, y = poly.exterior.coords.xy

		rows = len(elev_map)
		columns = len(elev_map[0])
		valid_count = 0
		for i in range(len(x)):
			height = 0.0
			vx = int(x[i])
			vy = int(y[i])  # vy = rows - vy
			if 0 <= vy < rows and 0 <= vx < columns:    # negative index would wrap around the raster
				height = elev_map[vy, vx]
			if height <= -99:
				continue
			if max_height < height:
				max_height = height

			valid_count = valid_count + 1
			t = t + height
		if valid_count == 0:
			return 0.0
		return max_height # t / valid_count
	except BaseException as err:
		print(err)

	return 0.0

def get_elevation_from_map(elev_map, polygon):
	poly1 = polygon.buffer(-args.height_building_offset, resolution=16, join_style=2, mitre_limit=1)	# default=-5.  ex) 3
	height1 = get_elevation_from_area(elev_map, poly1)

	poly2 = polygon.buffer(args.height_ground_offset, resolution=16, join_style=2, mitre_limit=1)	# default=10. ex) 3
	height2 = get_elevation_from_area(elev_map, poly2)

	height = np.abs(height1 - height2)
	if height > args.max_building_height:
		return -1.0

	return np.abs(height1 - height2)

def largest_polygon(poly):
	if isinstance(poly, MultiPolygon):
		return max(poly.geoms, key=lambda p: p.area)
	return poly

def read_band(infile, band=1):
	ds = gdal.Open(infile)
	b = ds.GetRasterBand(band)
	z = b.ReadAsArray().astype(np.float64)
	invalid = ~np.isfinite(z) | (z <= -99)	# same empty cell rule as get_elevation_from_area
	if b.GetNoDataValue() is not None:
		invalid |= z == b.GetNoDataValue()
	return z, invalid

def fill_invalid(z, invalid):
	# empty cells take the value of the nearest observed cell
	if not invalid.any() or invalid.all():
		return z
	index = ndimage.distance_transform_edt(invalid, return_distances=False, return_indices=True)
	return z[tuple(index)]

def get_ground_model(infile, dsm, invalid, pixel):
	# a ground raster from pcd_to_dtm --ground_filter smrf is used when it lies next to the input.
	# otherwise a grey opening wider than any building keeps the ground and removes what stands on it
	ground_file = os.path.splitext(infile)[0] + args.ground_suffix + '.tif'
	if os.path.isfile(ground_file):
		dtm, dtm_invalid = read_band(ground_file)
		if dtm.shape == dsm.shape and (~dtm_invalid).any():
			return fill_invalid(dtm, dtm_invalid), ground_file
		print(f'{ground_file} does not match the dsm grid. ground is estimated by opening')
	size = max(3, int(round(args.ndsm_window / pixel)) | 1)
	# the opening runs on the surface minus a plane fitted to its lower half. on a slope that reaches the
	# border the opening alone would cut the ground down there by up to half a window of slope
	z = fill_invalid(dsm, invalid)
	rows, cols = np.mgrid[0:z.shape[0], 0:z.shape[1]]
	a = np.c_[rows.ravel(), cols.ravel(), np.ones(z.size)]
	low = np.ones(z.size, bool)
	for i in range(2):
		coef = np.linalg.lstsq(a[low], z.ravel()[low], rcond=None)[0]
		residual = z.ravel() - a @ coef
		low = residual <= np.median(residual[low])
	trend = (a @ coef).reshape(z.shape)
	smooth = max(3, (size // 8) | 1)	# softens the steps the opening leaves on rough ground
	dtm = ndimage.uniform_filter(ndimage.grey_opening(z - trend, size=(size, size), mode='nearest'), smooth, mode='nearest')
	return dtm + trend, 'opening'

def extract_mask(gray, dsm, invalid, ground):
	if args.extract_method == 'pixel_threshold':
		ret, binary = cv2.threshold(gray, args.extract_pixel_min_value, args.extract_pixel_max_value, 0)
		return binary
	if args.extract_method == 'pixel_range':
		return cv2.inRange(gray, args.extract_pixel_min_value, args.extract_pixel_max_value)
	ndsm = dsm - ground
	mask = ~invalid & (ndsm >= args.ndsm_min_height) & (ndsm <= args.ndsm_max_height)
	if args.mask_open > 0:	# thin tree crowns and edges of walls do not survive an opening
		mask = ndimage.binary_opening(mask, iterations=args.mask_open)
	return mask.astype(np.uint8) * 255

def polygon_mask(shape, poly):
	mask = np.zeros(shape, dtype=np.uint8)
	poly = largest_polygon(poly)
	if poly is None or poly.is_empty:
		return mask.astype(bool)
	cv2.fillPoly(mask, [np.round(np.asarray(poly.exterior.coords)).astype(np.int32)], 1)
	for hole in poly.interiors:
		cv2.fillPoly(mask, [np.round(np.asarray(hole.coords)).astype(np.int32)], 0)
	return mask.astype(bool)

def get_robust_elevation(dsm, invalid, ground, polygon):
	# percentiles of all cells inside the footprint and on the ring around it, not of the outline vertices.
	# a roof edge, a tree or a neighbour on the ring then moves the value much less
	valid = ~invalid
	footprint = polygon_mask(dsm.shape, polygon)
	inner = polygon_mask(dsm.shape, polygon.buffer(-args.height_building_offset, join_style=2)) & valid
	if inner.sum() < 3:
		inner = footprint & valid
	if inner.sum() == 0:
		return -1.0, 0.0, 0.0
	roof = float(np.percentile(dsm[inner], args.roof_percentile))
	if ground is not None:
		base = float(np.median(ground[footprint])) if footprint.any() else float(np.median(ground[inner]))
	else:
		ring = polygon_mask(dsm.shape, polygon.buffer(args.height_ground_offset, join_style=2)) & ~footprint & valid
		if ring.sum() == 0:
			return -1.0, 0.0, roof
		base = float(np.percentile(dsm[ring], args.ground_percentile))
	height = roof - base
	if height <= 0.0 or height > args.max_building_height:
		return -1.0, base, roof
	return height, base, roof

def get_building_elevations(elev_map, polygons, dsm, invalid, ground):
	# (height, ground elevation, roof elevation) per polygon. height < 0 drops the polygon
	records = []
	for polygon in polygons:
		polygon = largest_polygon(polygon)
		if polygon is None or polygon.is_empty:
			records.append((-1.0, 0.0, 0.0))
			continue
		if args.height_method == 'robust':
			records.append(get_robust_elevation(dsm, invalid, ground, polygon))
			continue
		height = get_elevation_from_map(elev_map, polygon)
		base = get_elevation_from_area(elev_map, polygon.buffer(args.height_ground_offset, resolution=16, join_style=2, mitre_limit=1))
		records.append((height, base, base + height))
	return records

def save_mesh(out_fname, polygons, tm, elevation_file, elevations=None):
	try:
		if len(polygons) == 0:
			return

		elev_map = np.load(elevation_file + ".npy")

		# print(os. getcwd())
		# tex = None
		# image = cv2.imread("tex_brick.png") #, mode='RGB')
		# if image.size > 0:
		#    print(type(image))
		#    tex = pv.numpy_to_texture(image)

		meshes = []    
		for i in range(len(polygons)):
			polygon = polygons[i]

			polygon = largest_polygon(polygon)
			if polygon is None or polygon.is_empty:
				continue
			x, y = polygon.exterior.coords.xy
			height = elevations[i][0] if elevations else get_elevation_from_map(elev_map, polygon)
			if height < 0.0:
				continue

			coords = np.array([x, y])
			points_2d = coords.T  # shape (N, 2)
			N = len(points_2d)
			if N < 3:
				continue

			pt1 = points_2d[0]
			pt2 = points_2d[N - 1]
			if np.abs(pt2[0]-pt1[0]) < 0.00001 and np.abs(pt2[1]-pt1[1]) < 0.00001:
				points_2d = points_2d[:-1]

			for p in points_2d:
				p[0] = p[0] * tm[1] # points_3d[0] = points_3d[0] + tm[0] # + Xpixel * (1.0 / tm[1]) + Yline * tm[2]
				p[1] = p[1] * tm[5] # points_3d[1] = points_3d[1] + tm[3] # + Xpixel * (1.0 / tm[1]) + Yline * tm[5]

			def points_2d_to_poly(points, z): # Convert a sequence of 2d coordinates to a polydata with a polygon.
				faces = [len(points), *range(len(points))]
				poly = pv.PolyData([p + (z,) for p in points], faces=faces)
				return poly

			# extrude
			z0, z1 = 0.0, height
			points_2d = [tuple(p) for p in points_2d]
			polygon = points_2d_to_poly(points_2d, z0)

			# for hole_points in holes:
			#     polygon += points_2d_to_poly(hole_points, z0)
			# polygon_with_holes = polygon.delaunay_2d(edge_source=polygon)

			obj = polygon.extrude((0, 0, z1 - z0), capping=True)
			meshes.append(obj)

			# obj.textures['tex'] = pv.numpy_to_texture(image)
			# obj.texture_map_to_plane(use_bounds=True, inplace=True)
			# obj.plot(color='white', specular=1, screenshot='extruded.png')
			# obj.plot(color='red')			

		mesh = pv.PolyData()
		merged_mesh = mesh.merge(meshes)
		merged_mesh.save(out_fname)

		if args.log_view:
			# elevation view
			z = np.where(elev_map >= 0.0, elev_map, 0.0)
			for i in range(len(polygons)):
				try:
					polygon = polygons[i]
					poly = polygon # poly = polygon.buffer(-5.0, resolution=16, join_style=2, mitre_limit=1)
					if isinstance(poly, MultiPolygon):
						max_p = None
						for p in poly.geoms:    # fixed for shapely 2.0.0
							if max_p is None:
								max_p = p
							if max_p.area < p.area:
								max_p = p
						poly = max_p

					x, y = poly.exterior.xy
					y2 = y # [(y1 - rows) * -1.0 for y1 in y]
					plt.plot(x, y2)
				except Exception as e:
					pass
			plt.imshow(z, 'Greys_r')    # cmap='Reds') # 
			plt.show()

			try:
				# 3D view
				p = pv.Plotter()
				camera = pv.Camera()
				p.camera = camera
				p.camera.position = (0.0, 0.0, 200.0)
				p.camera.focal_point = (0.0, 0.0, 0.0)
				p.camera.up = (0.0, 1.0, 0.0)
				# p.camera.zoom(1.4)

				p.add_mesh(merged_mesh, smooth_shading = False) # , texture = tex)    
				p.show_axes()
				p.show()
			except Exception as e:
				pass
			
	except Exception as e:
		print(e)

def save_geojson(outfile, shp_fname):
	shp_file = gpd.read_file(shp_fname)
	shp_file.to_file(outfile, driver='GeoJSON')

def save_dataset(outfile, polygons, tm, elevation_file, elevations=None):
	datafile = open(outfile, 'w', newline='')
	if datafile == None:
		return

	writer = csv.writer(datafile) # delimiter=',', quotechar='|', quoting=csv.QUOTE_MINIMAL)
	writer.writerow(['ID', 'type', 'area', 'length', 'elevation', 'pos_x', 'pos_y', 'footprint', 'ground'])

	elev_map = np.load(elevation_file + ".npy")

	for i in range(len(polygons)):
		polygon = largest_polygon(polygons[i])
		if polygon is None or polygon.is_empty:
			continue

		x, y = polygon.exterior.coords.xy
		if elevations:
			height, ground = elevations[i][0], elevations[i][1]
		else:
			height = get_elevation_from_map(elev_map, polygon)
			ground = get_elevation_from_area(elev_map, polygon.buffer(args.height_ground_offset, resolution=16, join_style=2, mitre_limit=1))
		if height < 0.0:
			continue

		footprint = []       
		coords = np.array([x, y])
		points_2d = coords.T  # shape (N, 2)
		for p in points_2d: 
			p[0] = p[0] * tm[1] + tm[0]    # points_3d[0] = points_3d[0] + tm[0] # + Xpixel * (1.0 / tm[1]) + Yline * tm[2]
			p[1] = p[1] * tm[5] + tm[3]    # points_3d[1] = points_3d[1] + tm[3] # + Xpixel * (1.0 / tm[1]) + Yline * tm[5]
			footprint.append((p[0], p[1]))
		poly_footprint = Polygon(footprint)
		area = poly_footprint.area
		length = poly_footprint.length
		pos_x = poly_footprint.centroid.coords.xy[0][0]
		pos_y = poly_footprint.centroid.coords.xy[1][0]

		writer.writerow([i, 'building', area, length, height, pos_x, pos_y, footprint, ground])

	datafile.close()

def create_geometry_from_dtm(infile, outfile):
	timing = {}
	t0 = time.time()
	# load
	transform_json_file, projection_file, tm, proj, proj_data = save_transform_project_data(infile, outfile)    # clone_tiff('/home/ktw/Projects/pcd_pl/dtm_to_geo/dtm_im.tif', '/home/ktw/Projects/pcd_pl/dtm_to_geo/dtm_im_clone.tif')
	save_elevation_data(infile, outfile + "_elevation")
	convert_tiff_png(infile, outfile + ".png")   # '/home/ktw/Projects/pcd_pl/dtm_to_geo/dtm_im.tif', '/home/ktw/Projects/pcd_pl/dtm_to_geo/dtm_im.png')
	dsm, invalid = read_band(infile)
	ground, ground_source = None, None
	if args.extract_method == 'ndsm' or (args.height_method == 'robust' and args.robust_ground == 'dtm'):
		ground, ground_source = get_ground_model(infile, dsm, invalid, abs(tm[1]))
	timing['load'] = time.time() - t0

	# generate contour
	t0 = time.time()
	img = cv2.imread(outfile + ".png")  # flip = cv2.flip(img, 0)
	gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
	if args.log_view:
		# img = mpimg.imread(outfile + ".png")
		plt.imshow(gray)
		plt.show()		

	binary = extract_mask(gray, dsm, invalid, ground)

	contours, h = cv2.findContours(binary, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)  # https://opencv-python.readthedocs.io/en/latest/doc/15.imageContours/imageContours.html
	timing['extract'] = time.time() - t0

	# simplification
	t0 = time.time()
	scale_ratio = abs(tm[1] * tm[5])
	calculated_remove_area = args.remove_area / scale_ratio
	print(f'remove area={args.remove_area:.3f}, scale={scale_ratio:.3f}, calculated area={calculated_remove_area:.3f}')
	poly_objs = []
	for i in range(len(contours)):
		if len(contours[i]) > 2:	# small contours are removed by remove_area below
			xy = np.squeeze(contours[i])
			poly = Polygon(xy)
			area = poly.area
			if area <= calculated_remove_area:
				continue
			poly_objs.append(poly)

	print("Result = ", len(poly_objs))
	polygons = gpd.GeoDataFrame(poly_objs, columns = ['geometry'])
	simplified_polygons = polygons.simplify(args.simplify_factor)    # shapely, https://geopandas.org/en/stable/docs/reference/api/geopandas.GeoSeries.simplify.html
	timing['simplify'] = time.time() - t0

	t0 = time.time()
	elevations = get_building_elevations(np.load(outfile + "_elevation.npy"), list(simplified_polygons), dsm, invalid,
	                                     ground if args.robust_ground == 'dtm' else None)
	timing['elevation'] = time.time() - t0

	# save
	t0 = time.time()
	save_shp(outfile + ".shp", simplified_polygons, transform_json_file, proj)     # save_shp_with_elevation("/home/ktw/Projects/pcd_pl/output/volcano_data.txt", "/home/ktw/Projects/pcd_pl/output/volcano_elev.shp")
	save_mesh(outfile + ".ply", simplified_polygons, tm, outfile + "_elevation", elevations)
	save_dataset(outfile + '_' + args.output_dataset, simplified_polygons, tm, outfile + "_elevation", elevations)
	save_geojson(outfile + ".geojson", outfile + '.shp')
	timing['save'] = time.time() - t0

	buildings = [{'id': i, 'area': round(float(largest_polygon(p).area * scale_ratio), 2), 'height': round(float(e[0]), 3),
	              'ground': round(float(e[1]), 3), 'roof': round(float(e[2]), 3)}
	             for i, (p, e) in enumerate(zip(simplified_polygons, elevations)) if e[0] >= 0.0]
	return {'input': infile, 'output': outfile, 'ground_model': ground_source, 'mask_cells': int(np.count_nonzero(binary)),
	        'contours': len(contours), 'polygons': len(poly_objs), 'buildings': len(buildings),
	        'dropped_by_height': len(poly_objs) - len(buildings),
	        'seconds': {k: round(v, 3) for k, v in timing.items()}, 'building_list': buildings}

def str2bool(value):    # argparse's type=bool treats any non-empty string like 'false' as True
	return str(value).strip().lower() in ('true', '1', 'yes', 'on')

def main():
	parser = argparse.ArgumentParser()
	parser.add_argument('--input', type=str, required=True)
	parser.add_argument('--output', type=str, required=True)
	parser.add_argument('--log_view', type=str2bool, default=False, required=False)
	parser.add_argument('--simplify_factor', type=float, default=10.0, help='simplification factor')
	parser.add_argument('--remove_area', type=float, default=20.0, required=False)
	parser.add_argument('--extract_pixel_min_value', type=int, default=60, required=False)
	parser.add_argument('--extract_pixel_max_value', type=int, default=200, required=False)
	parser.add_argument('--height_building_offset', type=float, default=5.0, required=False)
	parser.add_argument('--height_ground_offset', '--height_ground_offest', dest='height_ground_offset', type=float, default=10.0, required=False)	# old misspelled name kept for existing SBDL files
	parser.add_argument('--max_building_height', type=float, default=100.0, required=False)
	parser.add_argument('--output_dataset', type=str, default="dataset.csv", required=False)  # TBD    
	parser.add_argument('--output_pset', type=str, default="json", required=False)  # not read. kept so older SBDL files still parse
	# pixel_threshold is the original behaviour: cv2.threshold keeps every pixel above the min value and ignores the max.
	# pixel_range keeps pixels between min and max. ndsm keeps cells between ndsm_min_height and ndsm_max_height
	# meters above the ground model, so sloped terrain is not taken for buildings
	parser.add_argument('--extract_method', type=str, default='pixel_threshold', choices=['pixel_threshold', 'pixel_range', 'ndsm'], required=False)
	parser.add_argument('--ndsm_min_height', type=float, default=3.0, required=False)
	parser.add_argument('--ndsm_max_height', type=float, default=80.0, required=False)
	parser.add_argument('--ndsm_window', type=float, default=20.0, required=False)	# meters. opening window of the ground model when there is no ground raster
	parser.add_argument('--ground_suffix', type=str, default='_ground', required=False)	# <input><ground_suffix>.tif written by pcd_to_dtm --ground_filter smrf
	parser.add_argument('--mask_open', type=int, default=1, required=False)	# opening iterations on the ndsm mask. 0 turns it off
	# vertex_max is the original behaviour: the highest outline vertex inside and around the footprint.
	# robust takes percentiles over all cells inside the footprint and on the ring around it
	parser.add_argument('--height_method', type=str, default='vertex_max', choices=['vertex_max', 'robust'], required=False)
	parser.add_argument('--roof_percentile', type=float, default=50.0, required=False)
	parser.add_argument('--ground_percentile', type=float, default=10.0, required=False)
	parser.add_argument('--robust_ground', type=str, default='ring', choices=['ring', 'dtm'], required=False)	# dtm takes the ground model under the footprint

	global args
	args = parser.parse_args() 

	files = [f for f in glob.glob(args.input + '*.tif') if not os.path.splitext(f)[0].endswith(args.ground_suffix)]
	print(files)

	start = time.time()
	records = []
	for index, infile in enumerate(files): 
		outfilename = scan_to_bim_lib.get_pcd_index_filepath(args.output, infile)        

		outfile, file_extension = os.path.splitext(outfilename) 
		records.append(create_geometry_from_dtm(infile, outfile))

	log = {'stage': 'dtm_to_geo', 'parameters': vars(args), 'files': records, 'seconds': round(time.time() - start, 3)}
	with open(args.output + '_log.json', 'w') as f:
		json.dump(log, f, indent=1)

if __name__ == "__main__":
	main()
