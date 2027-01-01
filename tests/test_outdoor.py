import os, csv, json
import numpy as np
import pytest
from conftest import run_module, requires_gdal, requires_ifc, requires_open3d
from fixtures import write_dsm, GROUND, BUILDINGS

pytestmark = [requires_gdal, requires_open3d]

DTM_TO_GEO_ARGS = ['--simplify_factor', 1.0, '--remove_area', 20.0,
                   '--extract_pixel_min_value', 60, '--extract_pixel_max_value', 255,
                   '--height_building_offset', 3.0, '--height_ground_offset', 3.0,
                   '--max_building_height', 100.0, '--output_dataset', 'dimension.csv']

def run_dtm_to_geo(tmp_path, *extra, dsm=None):
    os.makedirs(tmp_path / 'pcd_to_dtm')
    os.makedirs(tmp_path / 'dtm_to_geo')
    (dsm or write_dsm)(tmp_path / 'pcd_to_dtm' / 'pcd_to_dtm.tif')
    ret = run_module('dtm_to_geo/dtm_to_geo.py',
                     '--input', tmp_path / 'pcd_to_dtm' / 'pcd_to_dtm',
                     '--output', tmp_path / 'dtm_to_geo' / 'dtm_to_geo',
                     *(DTM_TO_GEO_ARGS + list(extra)), cwd=tmp_path)
    assert ret.returncode == 0, ret.stdout + ret.stderr
    with open(tmp_path / 'dtm_to_geo' / 'dtm_to_geo_dimension.csv') as f:
        return list(csv.DictReader(f))

def test_dtm_to_geo_extracts_every_building(tmp_path):
    rows = run_dtm_to_geo(tmp_path)
    assert len(rows) == len(BUILDINGS)
    for ext in ['.shp', '.geojson', '.ply', '_transform.json', '_projection.txt']:
        assert os.path.isfile(str(tmp_path / 'dtm_to_geo' / 'dtm_to_geo') + ext)

def test_dtm_to_geo_building_height_and_area(tmp_path):
    rows = sorted(run_dtm_to_geo(tmp_path), key=lambda r: float(r['area']))
    for row, (c, r, s, h) in zip(rows, sorted(BUILDINGS, key=lambda b: b[2])):
        assert float(row['elevation']) == pytest.approx(h - GROUND, abs=0.01)
        assert float(row['area']) == pytest.approx((s * 0.5) ** 2, rel=0.1)

def test_dtm_to_geo_accepts_old_ground_offset_name(tmp_path):
    rows = run_dtm_to_geo(tmp_path, '--height_ground_offest', 3.0)
    assert len(rows) == len(BUILDINGS)

def read_log(tmp_path):
    with open(tmp_path / 'dtm_to_geo' / 'dtm_to_geo_log.json') as f:
        return json.load(f)

def sloped_dsm(path):
    return write_dsm(path, slope=0.1)

def test_dtm_to_geo_writes_a_log(tmp_path):
    rows = run_dtm_to_geo(tmp_path)
    log = read_log(tmp_path)
    assert log['stage'] == 'dtm_to_geo'
    assert log['files'][0]['buildings'] == len(rows)
    assert {'load', 'extract', 'elevation', 'save'} <= set(log['files'][0]['seconds'])
    assert sorted(b['height'] for b in log['files'][0]['building_list']) == pytest.approx(sorted(float(r['elevation']) for r in rows))

def test_dtm_to_geo_pixel_range_keeps_the_upper_limit(tmp_path):
    # the scaled raster has the ground at 0, the low roof near 128 and the high roof at 255.
    # the original threshold keeps both roofs, a range up to 200 keeps only the low one
    rows = run_dtm_to_geo(tmp_path, '--extract_pixel_max_value', 200, '--extract_method', 'pixel_range')
    assert len(rows) == 1
    assert float(rows[0]['elevation']) == pytest.approx(BUILDINGS[0][3] - GROUND, abs=0.01)

def test_dtm_to_geo_ndsm_finds_buildings_on_sloped_ground(tmp_path):
    rows = run_dtm_to_geo(tmp_path, '--extract_method', 'ndsm', '--ndsm_window', 40.0, '--height_method', 'robust', dsm=sloped_dsm)
    assert len(rows) == len(BUILDINGS)
    for row, (c, r, s, h) in zip(sorted(rows, key=lambda r: float(r['area'])), sorted(BUILDINGS, key=lambda b: b[2])):
        assert float(row['area']) == pytest.approx((s * 0.5) ** 2, rel=0.1)
        assert float(row['elevation']) == pytest.approx(h - GROUND, abs=0.6)   # the ground rises 0.1 m per pixel under the ring
    assert read_log(tmp_path)['files'][0]['ground_model'] == 'opening'

def test_dtm_to_geo_threshold_merges_sloped_ground(tmp_path):
    # the original extraction takes the high end of the slope for a building
    rows = run_dtm_to_geo(tmp_path, '--extract_pixel_max_value', 255, dsm=sloped_dsm)
    areas = sorted(float(r['area']) for r in rows)
    assert not areas or areas[-1] > 2 * (BUILDINGS[1][2] * 0.5) ** 2

def test_dtm_to_geo_robust_height_ignores_a_tree_on_the_ring(tmp_path):
    # a 12 m tree right next to the first building lifts the highest ring vertex, not the ring percentile
    def tree_dsm(path):
        c, r, s, h = BUILDINGS[0]
        return write_dsm(path, extra=[(c + s, r, 6, 12.0)])
    robust = run_dtm_to_geo(tmp_path / 'robust', '--height_method', 'robust', dsm=tree_dsm)
    low = min(robust, key=lambda r: float(r['area']))
    assert float(low['elevation']) == pytest.approx(BUILDINGS[0][3] - GROUND, abs=0.01)
    assert float(low['ground']) == pytest.approx(GROUND, abs=0.01)

def test_dtm_to_geo_uses_the_ground_raster_next_to_the_input(tmp_path):
    def with_ground(path):
        from osgeo import gdal
        write_dsm(path, slope=0.1)
        ds = gdal.Open(str(path))
        z = ds.GetRasterBand(1).ReadAsArray()
        ground = GROUND + 0.1 * np.arange(z.shape[1], dtype=np.float32)[None, :].repeat(z.shape[0], axis=0)
        out = gdal.GetDriverByName('GTiff').CreateCopy(str(path).replace('.tif', '_ground.tif'), ds)
        out.GetRasterBand(1).WriteArray(ground)
        out = None
        return str(path)
    rows = run_dtm_to_geo(tmp_path, '--extract_method', 'ndsm', '--height_method', 'robust', '--robust_ground', 'dtm', dsm=with_ground)
    log = read_log(tmp_path)
    assert len(log['files']) == 1   # the ground raster is not taken as another input
    assert log['files'][0]['ground_model'].endswith('pcd_to_dtm_ground.tif')
    assert len(rows) == len(BUILDINGS)
    for row, (c, r, s, h) in zip(sorted(rows, key=lambda r: float(r['area'])), sorted(BUILDINGS, key=lambda b: b[2])):
        assert float(row['elevation']) == pytest.approx(h - GROUND - 0.1 * s * 0.5, abs=0.6)   # roof is level, ground under it rises

@requires_ifc
def test_geo_to_bim_outdoor_writes_one_solid_per_building(tmp_path):
    import ifcopenshell
    rows = run_dtm_to_geo(tmp_path)
    os.makedirs(tmp_path / 'geo_to_bim_outdoor')
    ret = run_module('geo_to_bim_outdoor/geo_to_bim_outdoor.py',
                     '--input', tmp_path / 'dtm_to_geo' / 'dtm_to_geo',
                     '--output', tmp_path / 'geo_to_bim_outdoor' / 'geo_to_bim_outdoor',
                     '--base_point', '[724840.0, 6181000.0]', cwd=tmp_path)
    assert ret.returncode == 0, ret.stdout + ret.stderr

    ifc = ifcopenshell.open(str(tmp_path / 'geo_to_bim_outdoor' / 'geo_to_bim_outdoor.ifc'))
    elements = ifc.by_type('IfcBuildingElementProxy')
    assert len(elements) == len(rows)
    depths = sorted(s.Depth for s in ifc.by_type('IfcExtrudedAreaSolid'))
    assert depths == pytest.approx(sorted(float(r['elevation']) for r in rows))
    for e in elements:
        assert e.ContainedInStructure, 'element is not placed in a storey'

def run_geo_to_bim(tmp_path, *extra):
    import ifcopenshell
    rows = run_dtm_to_geo(tmp_path)
    os.makedirs(tmp_path / 'geo_to_bim_outdoor')
    ret = run_module('geo_to_bim_outdoor/geo_to_bim_outdoor.py',
                     '--input', tmp_path / 'dtm_to_geo' / 'dtm_to_geo',
                     '--output', tmp_path / 'geo_to_bim_outdoor' / 'geo_to_bim_outdoor', *extra, cwd=tmp_path)
    assert ret.returncode == 0, ret.stdout + ret.stderr
    return rows, ifcopenshell.open(str(tmp_path / 'geo_to_bim_outdoor' / 'geo_to_bim_outdoor.ifc'))

@requires_ifc
def test_geo_to_bim_outdoor_places_buildings_on_the_ground(tmp_path):
    import ifcopenshell.util.placement
    rows, ifc = run_geo_to_bim(tmp_path)
    for e in ifc.by_type('IfcBuildingElementProxy'):
        matrix = ifcopenshell.util.placement.get_local_placement(e.ObjectPlacement)
        assert matrix[2][3] == pytest.approx(GROUND)

@requires_ifc
def test_geo_to_bim_outdoor_writes_map_conversion(tmp_path):
    rows, ifc = run_geo_to_bim(tmp_path)
    conversion = ifc.by_type('IfcMapConversion')[0]
    assert conversion.TargetCRS.Name == 'EPSG:25832'
    # default base point is the lower left corner of the footprints
    assert conversion.Eastings == pytest.approx(724840.0 + BUILDINGS[0][0] * 0.5, abs=1.0)

@requires_ifc
def test_geo_to_bim_outdoor_keeps_explicit_base_point_and_names(tmp_path):
    rows, ifc = run_geo_to_bim(tmp_path, '--base_point', '[724840.0, 6181000.0]', '--project_name', 'punktsky', '--site_name', 'block A')
    conversion = ifc.by_type('IfcMapConversion')[0]
    assert (conversion.Eastings, conversion.Northings) == (724840.0, 6181000.0)
    assert ifc.by_type('IfcProject')[0].Name == 'punktsky'
    assert ifc.by_type('IfcSite')[0].Name == 'block A'

@requires_ifc
def test_geo_to_bim_outdoor_properties_come_from_the_scan(tmp_path):
    import ifcopenshell.util.element
    rows, ifc = run_geo_to_bim(tmp_path)
    for e in ifc.by_type('IfcBuildingElementProxy'):
        psets = ifcopenshell.util.element.get_psets(e)
        assert 'Pset_WallCommon' not in psets
        assert psets['ScanToBIM']['GroundElevation'] == pytest.approx(GROUND)
        assert psets['ScanToBIM']['Height'] > 0

def test_geo_to_bim_outdoor_fails_on_missing_input(tmp_path):
    ret = run_module('geo_to_bim_outdoor/geo_to_bim_outdoor.py',
                     '--input', tmp_path / 'missing', '--output', tmp_path / 'out', cwd=tmp_path)
    assert ret.returncode != 0
