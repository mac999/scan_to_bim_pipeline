# SBDL reference

An SBDL file is a JSON object. Each key that starts with `pipeline.` is a pipeline, and its value is the list of stages run in order.

```
{
    "pipeline.<name>": [
        {"type": "<stage>", "<parameter>": <value>, ...},
        ...
    ]
}
```

`pipeline/app.py` looks for `<input name>_scan_to_bim.json` next to each input file (the suffix is `pipeline_tag` in `pipeline/config.json`), or uses the file given with `--pipeline`. `--stage <regex>` limits the run to the matching pipelines, for example `--stage indoor_rule`. All options of app.py and the configuration files are listed in [cli.md](./cli.md).

## How a stage runs

A stage is a separate program. For `"type": "pcd_to_seg"` the pipeline runs, in this order of preference,

1. `<bin_path>/pcd_to_seg/pcd_to_seg.py` with python,
2. `<bin_path>/bin/pcd_to_seg`, the C++ build output,
3. the command in the stage's `cmd` key, if one is given.

Every other key of the stage is passed as `--<key> <value>`. The program also receives `--input` and `--output`. The first stage gets the input file; each later stage gets the output prefix of the stage before it, `output/<input name>/<stage>/<stage>`.

In a value, `$output_path/` is replaced by `output/<input name>/`, so a stage can read what another pipeline wrote for the same input, for example `"label_cloud": "$output_path/pcd_to_seg_ml/pcd_to_seg_ml.las"`.

Most stages write `<output>_log.json` with their parameters, counts and run time. The benchmarks in `benchmark/` read these logs. `pipeline/app.py` writes `pipeline_log.json` in the output folder of each input with the exit code and seconds of every stage, and exits with 1 when a stage failed.

Keys that are not passed on:

| key | meaning |
|---|---|
| `type` | stage name |
| `active` | `false` skips the stage and reuses the output already on disk |
| `cmd` | command to run instead of the stage program. `$bin_path/` is replaced |
| `note` | free text |

If a stage exits with a non-zero code, or its program is not found, the rest of that pipeline is not run.

Python stages reject unknown parameters. The C++ stages print `unknown option ignored: --<key>` and continue.

## Stages

### data_to_format

Converts the input with PDAL.

| parameter | default | |
|---|---|---|
| `output_type` | required | output extension, for example `.pcd` |
| `transform_matrix` | identity | 4x4 row major matrix for `filters.transformation` |

PDAL cannot read a PCD file with a padding field (`_`), which PCL writes and the conference_room1 sample has. Start such a pipeline at `pcd_to_seg`.

### pcd_to_dtm

Rasterizes a point cloud with PDAL `writers.gdal`. All points are used, so the result is a surface model including buildings. With `ground_filter` `smrf` it also writes `<output>_ground.tif` from the points that PDAL `filters.smrf` marks as ground, on the same grid, which `dtm_to_geo` then uses as the ground model.

| parameter | default | |
|---|---|---|
| `resolution` | 0.2 | cell size in meters |
| `gdal_output_type` | all | `writers.gdal` output_type |
| `transform_matrix` | identity | 4x4 row major matrix |
| `classification` | building | not applied yet |
| `pdal_pipeline` | | not used. the PDAL pipeline is written next to the output |
| `ground_filter` | none | `smrf` also writes the ground raster |
| `ground_suffix` | _ground | file name suffix of the ground raster |
| `smrf_slope`, `smrf_window`, `smrf_threshold`, `smrf_scalar` | 0.15, 18, 0.5, 1.25 | `filters.smrf` options. the window in meters must be wider than the widest building |
| `ground_output_type` | min | `writers.gdal` output_type of the ground raster |
| `ground_window_size` | 0 | cells. fills empty ground cells from their neighbours |

### dtm_to_geo

Extracts building footprints from the raster and estimates their heights. Writes `.shp`, `.geojson`, `.ply` and `_<output_dataset>`, a CSV with one row per building.

How a cell becomes a building is set by `extract_method`:

- `pixel_threshold`, the default and the original behaviour: the raster is scaled to gray levels 0-255 and every pixel above `extract_pixel_min_value` is kept. The gray levels depend on the lowest and highest cell of the raster, so on sloped ground the high end of the slope is taken for a building.
- `pixel_range`: pixels between `extract_pixel_min_value` and `extract_pixel_max_value`.
- `ndsm`: cells between `ndsm_min_height` and `ndsm_max_height` meters above a ground model. The ground model is `<input>_ground.tif` from `pcd_to_dtm --ground_filter smrf` when it lies next to the input, otherwise a grey opening of the surface with a `ndsm_window` wide window, run after removing a plane fitted to the lower half of the surface.

`height_method` `vertex_max`, the default, takes the highest outline vertex inside and around the footprint. `robust` takes the `roof_percentile` of all cells inside the footprint and, with `robust_ground` `ring`, the `ground_percentile` of the cells on the ring around it, or with `dtm` the median of the ground model under the footprint.

| parameter | default | |
|---|---|---|
| `extract_method` | pixel_threshold | `pixel_threshold`, `pixel_range` or `ndsm` |
| `extract_pixel_min_value` | 60 | gray level (0-255) above which a pixel belongs to a building |
| `extract_pixel_max_value` | 200 | upper gray level with `pixel_range`. with `pixel_threshold` it is only the output value of `cv2.threshold` |
| `ndsm_min_height`, `ndsm_max_height` | 3, 80 | meters above the ground model |
| `ndsm_window` | 20 | meters. opening window when there is no ground raster |
| `mask_open` | 1 | opening iterations on the ndsm mask, removes thin tree crowns. 0 turns it off |
| `ground_suffix` | _ground | suffix of the ground raster next to the input |
| `height_method` | vertex_max | `vertex_max` or `robust` |
| `roof_percentile`, `ground_percentile` | 50, 10 | percentiles for `robust` |
| `robust_ground` | ring | `ring` or `dtm` |
| `remove_area` | 20.0 | footprints smaller than this, in square meters, are dropped |
| `simplify_factor` | 10.0 | footprint simplification tolerance in pixels |
| `height_building_offset` | 5.0 | inward buffer in pixels where the roof height is sampled |
| `height_ground_offset` | 10.0 | outward buffer in pixels where the ground height is sampled. `height_ground_offest` is accepted too |
| `max_building_height` | 100.0 | taller results are dropped |
| `output_dataset` | dataset.csv | CSV suffix |
| `log_view` | false | show plots |

### geo_to_bim_outdoor

Reads `<input>_dimension.csv` and writes one extruded `IfcBuildingElementProxy` per building, placed on its ground elevation, with the property set `ScanToBIM`.

| parameter | default | |
|---|---|---|
| `base_point` | lower left of the footprints | `[x, y]` subtracted from map coordinates |
| `crs` | from `<input>_projection.txt` | EPSG code for `IfcMapConversion` |
| `project_name` | Scan to BIM project | |
| `site_name` | My Site | |

### pcd_to_seg (C++)

Repeated RANSAC plane extraction. Writes `<output>_@<n>.pcd` per plane.

| parameter | default | |
|---|---|---|
| `iteration` | 100 | RANSAC iterations |
| `threshold` | 0.11 | distance to the plane in meters |
| `projection` | true | project the inliers on the plane |
| `min_points_ratio` | 0.2 | stop when fewer points than this ratio remain |
| `output_type` | pcd | `pcd` or `json` |
| `cluster_tolerance` | 0 | meters. above 0 each plane is split into parts further apart than this, for example two rooms whose walls lie in one plane, or desks of one height. 0 keeps one segment per plane |
| `cluster_min_points` | 50 | parts with fewer points are dropped |

`<output>_log.json` lists the planes and the segments with their points and plane coefficients.

### pcd_to_clean

Outlier removal with Open3D. Each filter is skipped when its size parameter is 0. LAS and LAZ input is read with laspy and written as PCD.

| parameter | default | |
|---|---|---|
| `voxel_down_size` | 0.0 | |
| `uniform_down_sample` | 0 | |
| `stat_neighbors`, `stat_std_ratio` | 10, 1.0 | statistical outlier removal |
| `nb_radius_points`, `nb_radius` | 50, 0.1 | radius outlier removal |

### seg_to_geo (C++)

Hull of each segment. Writes `<output>_@<n>.pcd` and `.json`.

| parameter | default | |
|---|---|---|
| `hull_type` | cc | `cc` concave, otherwise convex |
| `alpha` | 0.15 | concave hull alpha |
| `output_type` | pcd | |

### geo_to_bim_indoor

Labels each segment as wall, floor or ceiling from its normal and height, and writes an IFC file with an `IfcWall`, `IfcSlab` (FLOOR) or `IfcCovering` (CEILING) per segment.

With `horizontal_rule` `absolute`, the default, a level segment below `floor_max_height` is a floor and any other level segment a ceiling, so a table becomes a ceiling. With `relative`, the lowest level segment that is at least `slab_min_area_ratio` of the widest one sets the floor level and the highest such segment the ceiling level. Level segments within `floor_band` or `ceiling_band` of them are floors or ceilings, the others are labeled `other` and not exported.

With `label_cloud`, a las or laz file with a class per point (the output of `pcd_to_seg_ml`) decides the label: the class most of the segment points have within `label_distance`, mapped to wall, floor, ceiling or other by `label_map`. The class names come from the `_log.json` next to the file, or from `label_names`. The rule label is kept when the majority is below `label_min_ratio` or does not fit the plane, a vertical segment is never a floor.

With `corner_buffer` above 0, each segment is fitted to a plane and outlined in it. Where two planes come within the buffer of their intersection line, both outlines are extended or trimmed to that line, and corners are filled out to the point where the edges meet. Each outline is saved as `<output>_@<index>_<label>_polygon.json` (GeoJSON Polygon, 3D), all of them as `<output>_polygon.ply`, and the IFC elements are the outlines extruded by `element_thickness` away from the room center. A plane that crosses another one in its middle (a table top against a wall) is left as it is.

| parameter | default | |
|---|---|---|
| `wall_min_angle`, `wall_max_angle` | 30, 150 | normal angle to +Z in degrees for a wall |
| `wall_height` | 3.5 | |
| `floor_max_height` | 0.5 | a horizontal segment below this z is a floor, otherwise a ceiling |
| `alpha` | 0.0 | alpha shape of the boundary. 0 gives the convex hull |
| `element_thickness` | 0.2 | minimum thickness of an element in meters |
| `corner_buffer` | 0.0 | largest gap in meters closed between neighbouring planes. 0 keeps one box per segment |
| `corner_min_angle` | 30 | planes closer in angle than this do not share an edge |
| `axis_snap_angle` | 10 | planes within this angle of level or vertical are made exactly level or vertical |
| `polygon_tolerance` | 0.05 | outline simplification in meters |
| `corner_reach` | 1.0 | distance in meters over which a corner is filled out to the point where two edges meet |
| `output_ifc` | true | |
| `project_name`, `site_name`, `building_name`, `storey_name` | | IFC names |
| `log_view` | false | show plots |
| `horizontal_rule` | absolute | `absolute` or `relative` |
| `floor_band`, `ceiling_band` | 0.3, 0.3 | meters from the floor and ceiling level, for `relative` |
| `slab_min_area_ratio` | 0.3 | share of the widest level segment a floor or ceiling needs, for `relative` |
| `min_room_height` | 1.8 | meters. closer floor and ceiling levels count as one slab |
| `room_percentile` | 1.0 | lowest and highest points left out when halving the room |
| `label_cloud` | | las or laz with point classes |
| `label_names` | | json list of class names by id, when there is no log |
| `label_map` | label_map.json | class name to wall, floor, ceiling or other, relative to the module |
| `label_distance` | 0.15 | meters from a segment point to a labeled point |
| `label_min_ratio` | 0.5 | share of the majority class to replace the rule |
| `label_samples` | 2000 | segment points looked up per segment |

`<output>_log.json` lists each segment with its rule label, point label and share, and the final label.

### pcd_to_cylinder

The pipe stages, with results on a sample scan, are also described in [pipe.md](./pipe.md).

Extracts cylinders, such as pipes, with RANSAC. A seed point and a neighbour with their normals give a cylinder hypothesis; the hypotheses are scored around the seed, the best one is refined by least squares on all points (axis from the normals, circle fit across the axis) and cut where its points stop along the axis. A cylinder is kept when its points cover an unbroken arc of at least `min_coverage`, so a pipe scanned from one side is still found while a false cylinder touching several pipes is not. Its points are then removed and the search goes on until `max_failures` seeds in a row give nothing.

Reads every point cloud that matches the input prefix, LAS and LAZ included. Writes `<output>_@<n>.pcd` with the points of each cylinder, `<output>_residual.pcd` with the rest and `<output>_cylinder.json` with start, end, axis, radius, length, number of points and coverage of each cylinder. `<output>_log.json` holds the parameters, the counts and the cylinders rejected by `pipe_angles`, whose points are in `<output>_rejected_@<n>.pcd`.

| parameter | default | |
|---|---|---|
| `voxel_size` | 0.0 | 0 keeps the input density |
| `normal_radius`, `normal_max_nn` | 0.03, 40 | normal estimation. keep the radius below twice the smallest pipe radius |
| `min_radius`, `max_radius` | 0.01, 0.3 | |
| `distance_tolerance` | 0.005 | distance of an inlier from the cylinder surface |
| `normal_angle` | 20 | largest angle in degrees between a normal and the direction from the axis |
| `min_points` | 150 | |
| `min_length` | 0.15 | |
| `max_gap` | 0.05 | a cylinder is cut where its points stop for longer than this along the axis |
| `min_coverage` | 0.25 | shortest unbroken arc around the axis, as a fraction of the circle |
| `axis_snap_angle` | 5 | axes within this angle of x, y or z are made parallel to it |
| `hypotheses` | 50 | hypotheses scored per seed point |
| `max_failures` | 200 | |
| `seed` | 0 | random seed, for repeatable results |
| `pipe_angles` | [] | fitting angles, e.g. [45, 90]. axes that are not level, vertical or at a multiple of these angles from them, in plan from the grid, are rejected. [] allows any axis |
| `grid_azimuth` | 0 | plan direction of the building grid from x, in degrees |
| `tiles` | [1, 1] | tiles along x and y, or x, y and z. [1, 1] searches the whole cloud at once |
| `tile_overlap` | 0 | margin around each tile. 0 takes max(`min_length`, 2 x `max_radius`) + `max_gap` |
| `tile_workers` | 1 | tiles searched in parallel processes |

With more than one tile, each tile is searched together with the margin around it. A cylinder that crosses a tile border is then found with at least the margin of its length in some tile, so the thresholds above still hold. Pieces of one cylinder from neighbouring tiles are joined, refitted on all their points and checked once more against the thresholds. A point found by two cylinders stays with the larger one.

### cylinder_to_pipe

Merges cylinders on one axis into straight pipes, snaps their radii to nominal sizes and joins two pipe ends that point at a common corner with an elbow. The elbow is a torus segment tangent to both pipes; both pipes are cut or extended to its tangent points. A short pipe in the corner of an elbow, at an angle to both pipes, is a piece of the bend and is dropped. Two parallel pipes joined by a short pipe at 45 degrees are an offset and keep the short pipe. Writes `<output>_pipe.json` (pipes and elbows), `<output>_pipe.ply` and `<output>_log.json` with the parameters, the counts and the pipes that were dropped, with the reason.

| parameter | default | |
|---|---|---|
| `merge_angle` | 5 | largest angle in degrees between cylinders that are merged |
| `merge_distance` | 0.02 | largest offset between their axes |
| `merge_gap` | 0.3 | largest gap between them along the axis |
| `radius_tolerance` | 0.01 | largest radius difference for merges and elbows |
| `pipe_standard` | cylinder_to_pipe/pipe_standard.json | nominal sizes and elbow rules. empty keeps the measured radii |
| `nominal_tolerance` | 0.005 | largest radius change when a radius is snapped to a nominal size |
| `min_pipe_length` | 0.05 | |
| `elbow_angle_tolerance` | 10 | largest difference in degrees from an elbow angle of the standard |
| `elbow_axis_tolerance` | 1.0 | largest distance between the two axes, in pipe radii |
| `elbow_reach` | 0.5 | largest distance from a pipe end to the corner |
| `elbow_piece_length` | 0.3 | shorter pipes in the corner of an elbow are dropped |
| `min_length_ratio` | 0 | pipes shorter than this many diameters and not joined by an elbow are dropped. 0 keeps them |

The pipe standard file holds what a pipe standard defines. Relative paths are taken from the working directory, then from the repository root.

```
{
    "name": "KS D 3507 ...",
    "sizes": [{"name": "80A", "outer_diameter": 0.0891, "bend_radius": 0.1143}, ...],
    "elbow": {"angles": [45, 90], "bend_ratio": 1.5, "min_bend_ratio": 1.0}
}
```

`sizes` lists the nominal sizes with their outer diameters in meters. `bend_radius` of a size is the bend radius of its elbows; sizes without it use `bend_ratio` x outer diameter. `angles` are the elbow angles made by fittings, so two pipes at another angle are not joined. When the pipes are too short for the bend, the bend is made tighter down to `min_bend_ratio` x outer diameter, otherwise no elbow is made.

### geo_to_bim_pipe

Maps the pipes and elbows of `<input>_pipe.json` to IFC elements with a rule file and writes `<output>.ifc`. A pipe is an extruded circle, an elbow a disk swept along an arc (IfcSweptDiskSolid). Every element gets the property set `ScanToBIM` with the values below and the properties of its rule.

| parameter | default | |
|---|---|---|
| `mapping_rule` | geo_to_bim_pipe/pipe_mapping_rule.json | |
| `project_name`, `site_name`, `building_name`, `storey_name` | | IFC names |

The rule file is a list of rules. The first rule whose conditions hold maps an element; an element with no rule is left out.

```
{
    "rules": [
        {
            "condition": [["kind", "==", "pipe"], ["orientation", "==", "vertical"]],
            "logic": "and",
            "type": "IfcPipeSegment",
            "predefined_type": "RIGIDSEGMENT",
            "name": "riser {nominal}",
            "properties": {"Material": "carbon steel"}
        }
    ]
}
```

A condition is `[parameter, operator, value]` with the operators `==`, `!=`, `<`, `<=`, `>`, `>=` and `in`. `logic` is `and` (default) or `or`. The parameters are `kind` (pipe, elbow), `radius`, `diameter`, `length`, `nominal`, `orientation` (vertical, horizontal, inclined), `angle`, `points` and `coverage`. `name` may use them as `{parameter}`.

### pcd_to_seg_ml

Labels every point with a deep learning segmentation model. It reads las, laz, pcd, ply, xyz and pts and writes `<output>.las` or `.laz` with the class id in the `classification` field. `geo_to_bim_indoor` can read it with `label_cloud`.

The stage runs in a docker image: `docker/build_docker_open3d` for framework `open3d_ml`, `docker/build_docker_pesn` for framework `pesn`. `cmd` starts the container through `docker/docker_ml_gpu.sh`, which mounts the repository at `/pcd_pl`. `remote_io_root` maps the input and output paths to that mount.

| parameter | default | |
|---|---|---|
| `model` | model_randlanet_s3dis.json | model file, relative to the module |
| `output_format` | las | `las` or `laz` |
| `color` | class | rgb of the output points: `class` color, or the `original` color of the input |
| `remote_io_root` | `$bin_path:/pcd_pl/` | host to container path mapping |

A las or laz input is copied with all its dimensions and its CRS, and only `classification` and, with `color` `class`, the rgb are replaced. `<output>_log.json` lists the parameters and the point count of each class.

The model file names the network and its classes:

```
{
    "name": "RandLA-Net S3DIS",
    "framework": "open3d_ml",
    "model_config": "configs/randlanet_s3dis.yml",
    "ckpt": "logs/randlanet_s3dis_202201071330utc.pth",
    "ckpt_url": "https://storage.googleapis.com/open3d-releases/model-zoo/randlanet_s3dis_202201071330utc.pth",
    "feature": "rgb",
    "classes": [{"name": "ceiling", "color": [233, 229, 107]}, ...]
}
```

| key | |
|---|---|
| `framework` | `open3d_ml` or `pesn` |
| `model_config` | Open3D-ML yml of the network. `model.name` and `pipeline.name` select the classes of `open3d.ml.torch` |
| `ckpt`, `ckpt_url` | checkpoint, downloaded from `ckpt_url` when missing. relative paths are taken from the module |
| `feature` | input feature next to xyz: `rgb` (0-255) or `normal` (estimated when the cloud has none). must match the checkpoint |
| `classes` | name and rgb of each class id, in the order of the network output. at most 32, the limit of las point format 3 |

A `pesn` model file (`model_pesn_room.json`) runs PointEdgeSegNet `inference.py --domain <domain>` from `pesn_root` as a separate process, so its modules and torch build stay apart from the pipeline.

| key | |
|---|---|
| `pesn_root` | PointEdgeSegNet checkout. the `PESN_ROOT` environment variable wins, the pesn image sets it to `/opt/point_edge_seg_net` |
| `domain` | domain recipe of the checkout, for example `room` |
| `ckpt` | checkpoint, relative to `pesn_root` |
| `protocol`, `batch_size` | passed to `inference.py` |
| `python` | interpreter for `inference.py`. `PESN_PYTHON` wins, the default is the interpreter of the stage |
| `server`, `server_timeout` | url of a running `pesn_server.py` and the seconds to wait for one file (1800). the `PESN_SERVER` environment variable wins. with a server the stage needs neither the checkout nor torch |

`pesn_server.py` loads the checkpoint once and labels the clouds sent to it, so the stage does not start python, import torch and load the checkpoint for every file. It runs with the python of the PESN environment and checks that its classes match the model file before the first file. See doc/serving.md.

The log also lists `class_names`, the seconds the model took per file and `backend` (`pesn`, `open3d_ml` or the server url).

## pipeline/config.json

| key | |
|---|---|
| `root_path`, `bin_path`, `lib_path`, `data_path` | relative paths are resolved from the repository root |
| `data_ext` | input extensions picked up from `--input_path` |
| `pipeline_tag` | SBDL file suffix looked up next to each input |
