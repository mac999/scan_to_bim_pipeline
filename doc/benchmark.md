# Benchmarks

The benchmarks in `benchmark/` run the stages the way `pipeline/app.py` does, each stage as its own process, and score what they write. They read the `_log.json` of the stages for counts and run times. Every setting is in a JSON file next to the script; results go to `output/benchmark/<name>/` as `runs.csv`, `summary.json` and figures.

```
python benchmark/bench_outdoor.py                 # about 5 minutes with 8 workers
python benchmark/bench_indoor.py                  # needs prepared S3DIS rooms, see below
python benchmark/bench_sbdl_gen.py                # needs an OpenAI compatible server, ollama by default
python benchmark/bench_serving.py                 # job server and PESN server, see doc/serving.md
```

The numbers below are from January 2027 on one aarch64 machine with an NVIDIA GB10 (PDAL 2.7, PCL 1.14, Open3D 0.18).

## Outdoor building extraction

`bench_outdoor.py` generates airborne scans of 120 x 120 m with terrain, buildings with flat or gabled roofs, L shapes and courtyards, and trees. Eight pulses per square meter, one return each, 0.03 m noise. There are three families (flat ground, hilly ground, dense and larger buildings on gentler slopes), eight scenes each, and every scene is run in five settings: clean, 0.2 m extra vertical noise, 25 % of the points kept, a 20 % wide strip removed, and all of it together with 1 % outliers. The true footprint, terrain and roof are known per 0.5 m cell.

Each method is a set of `pcd_to_dtm` and `dtm_to_geo` parameters at 0.5 m resolution. All other parameters are the same in every method (`dtm_to_geo_common` in `bench_outdoor.json`):

| method | `pcd_to_dtm` | `dtm_to_geo` |
|---|---|---|
| original | | defaults: `pixel_threshold`, `vertex_max` |
| A1 pixel range | | `extract_method` pixel_range |
| A3 robust heights | | `height_method` robust |
| A4 nDSM, opening ground | | `extract_method` ndsm, `ndsm_window` 40 |
| A4 nDSM, smrf ground | `ground_filter` smrf | `extract_method` ndsm |
| A3 + A4 | `ground_filter` smrf | ndsm, robust, `robust_ground` dtm |

Scenes are the unit: the five settings are averaged per scene first, then the 24 scenes. Intervals are 95 % bootstrap intervals over scenes, p values are Wilcoxon signed rank tests against the original method with Holm correction.

| method | footprint IoU | 3D volume IoU | height MAE, m | building F1 | boundary F1 (1 m) |
|---|---|---|---|---|---|
| original | 0.426 (0.350 - 0.500) | 0.344 | 7.59 | 0.461 | 0.439 |
| A1 pixel range | 0.303 (0.257 - 0.352) | 0.161 | 7.21 | 0.328 | 0.355 |
| A3 robust heights | 0.432 (0.355 - 0.508) | 0.371 | 4.46 | 0.461 | 0.438 |
| A4 nDSM, opening ground | 0.534 (0.467 - 0.592) | 0.318 | 6.85 | 0.559 | 0.474 |
| A4 nDSM, smrf ground | 0.678 (0.635 - 0.714) | 0.388 | 6.92 | 0.862 | 0.636 |
| A3 + A4 | 0.678 (0.635 - 0.714) | 0.647 | 1.18 | 0.862 | 0.636 |

Against the original method, A4 with the smrf ground adds 0.252 IoU (0.200 - 0.300, p < 0.001) and the opening ground 0.107 (p < 0.001). A3 alone changes the footprints very little (+0.006, p 0.07) but brings the height error from 7.6 m to 4.5 m. A3 and A4 together keep the footprints of A4 and bring the volume IoU from 0.34 to 0.65 and the height error to 1.2 m.

A1 on its own is worse than the original. The gray levels are the raster scaled between its lowest and highest cell, so 200 cuts off every roof in the top fifth of the height range. A fixed gray range cannot be right for every scene, which is why A1 stays an option and the original threshold stays the default.

<img width="900" src="./benchmark/synthetic_family.png"/>

The original method holds on flat ground (0.638) and fails on slopes (0.190): the high end of the slope passes the gray threshold and becomes one large building. The nDSM methods do not depend on the slope.

<img width="900" src="./benchmark/example_scene.png"/>

<img width="900" src="./benchmark/synthetic_robustness.png"/>

With everything combined (25 % of the points, noise, a strip and outliers) the original drops to 0.188 and the smrf nDSM keeps 0.674. The removed strip costs every method, since nothing fills a gap in the scan.

Found on the way and not changed yet: `dtm_to_geo` traces the footprint through the centers of the boundary cells and converts cell indices to map coordinates at the cell corner. Footprints come out half a cell smaller and half a cell to the south east. This costs all methods a few points of IoU and boundary F1 at 0.5 m.

Real scans with reference footprints can be added under `external_scenes` in `bench_outdoor.json`: a point cloud, a vector file of the reference outlines (shp, geojson or dxf) and optionally the evaluation area. The ISPRS Vaihingen benchmark data (3D semantic labeling points and the reconstruction reference outlines) fits this, but the data are for research use only and have to be downloaded by the user after accepting the ISPRS terms. No real scan was scored for this page.

## Indoor scan to BIM

`bench_indoor.py` runs the stages of `pipeline.indoor_rule` in the conference_room1 SBDL with its parameters. A method only overrides stage parameters (`methods` in `bench_indoor.json`):

| method | change |
|---|---|
| original rule | none |
| 7 level rule | `geo_to_bim_indoor` `horizontal_rule` relative |
| 7 + 8 plane parts | and `pcd_to_seg` `cluster_tolerance` 0.2 |
| 7 + 8 + 10 point labels | and `geo_to_bim_indoor` `label_cloud` from `pcd_to_seg_ml` with `model_pesn_room.json` |

Two data sets:

- 16 rooms of S3DIS Area 5 (conference rooms, offices, WCs, pantry, storage, lobby, hallway), which the PointEdgeSegNet room checkpoint did not see in training. `benchmark/prepare_s3dis.py` turns them into `.npz` files with one point per 2 cm voxel.
- 16 synthetic room pairs: two rooms side by side with a 0.3 m partition, tables and cabinets. The outer walls of both rooms lie in one plane, and every surface is its own instance.

Each segment takes the class of its points (wall, floor, ceiling or other, through `geo_to_bim_indoor/label_map.json`). Segment accuracy is the share of segment points whose segment label matches their true class.

| method | segment accuracy, S3DIS | level segments exported as slab by mistake, per room | wall precision | IFC elements | surface instance F1, synthetic |
|---|---|---|---|---|---|
| original rule | 0.727 (0.668 - 0.784) | 0.69 | 0.643 | 6.4 | 0.140 |
| 7 level rule | 0.778 (0.722 - 0.830) | 0.00 | 0.643 | 5.8 | 0.140 |
| 7 + 8 plane parts | 0.781 (0.727 - 0.832) | 0.44 | 0.647 | 12.1 | 0.486 |
| 7 + 8 + 10 point labels | 0.836 (0.785 - 0.878) | 0.12 | 0.788 | 8.8 | |

All three changes raise the segment accuracy on S3DIS over the original rule (+0.051, +0.054 and +0.109, p < 0.004). The level rule removes every table or shelf exported as a ceiling. The plane parts split the outer wall plane of the synthetic room pairs into one segment per room (instance F1 0.14 to 0.49), and on S3DIS they split desks and cabinets off the floor and wall planes, which then need the point labels: parts of a floor plane that are really clutter still count as floor with the geometry rule alone. The point labels move wall precision from 0.65 to 0.79 and wall recall from 0.50 to 0.43, since wall parts covered by boards, bookcases or clutter become `other`.

The recall of walls, floors and ceilings (0.50, 0.80 and 0.82) is set by `min_points_ratio` 0.2 of the sample SBDL: `pcd_to_seg` stops when a fifth of the points is left, after six to seven planes.

<img width="900" src="./benchmark/indoor_s3dis.png"/>

<img width="900" src="./benchmark/indoor_synthetic.png"/>

### Point labels

`pcd_to_seg_ml` with `model_pesn_room.json` on the same 16 rooms, one GPU:

| | |
|---|---|
| overall accuracy | 0.846 (0.802 - 0.882) |
| mean IoU over 13 classes | 0.711 (0.649 - 0.758) |
| accuracy on wall, floor, ceiling, other | 0.919 |
| seconds per room (130 000 - 380 000 points) | 20.4 |

<img width="900" src="./benchmark/ml_points.png"/>

Beam and sofa are missing from most of these rooms, so their IoU is 0. The RandLA-Net model file was not scored: the Open3D builds for aarch64 come without the torch operators it needs.

## SBDL generator

`bench_sbdl_gen.py` sends the 12 requests in `sbdl_prompts.json` (Korean and English; indoor, outdoor, pipe, conversion and point labeling) to `sbdl_gen` with each model and checks the answer against the expected stage list and parameter values. Models ran on a local ollama server, temperature 0, two repairs at most.

| model | valid at once | valid after repair | stage list right | parameters right | seconds per request |
|---|---|---|---|---|---|
| qwen2.5-coder:14b | 0.75 | 1.00 | 0.83 | 0.95 | 13.7 |
| qwen2.5-coder:32b | 0.75 | 1.00 | 0.75 | 0.95 | 35.8 |
| qwen3:14b | 0.42 | 1.00 | 0.92 | 1.00 | 91.8 |
| gemma2:9b | 0.50 | 1.00 | 0.67 | 0.68 | 19.2 |
| llama3.1:8b | 0.17 | 0.50 | 0.58 | 0.23 | 19.8 |
| exaone3.5:7.8b | 0.42 | 0.42 | 0.25 | 0.45 | 38.6 |

The repair round matters: with the error list sent back, four of the six models end with a valid file for every request. The most common error left in a valid file is a missing `pcd_to_clean` between `pcd_to_seg` and `seg_to_geo`. qwen2.5-coder:14b is the default in `sbdl_gen/sbdl_gen_config.json` for its speed; qwen3:14b is the most accurate.

<img width="900" src="./benchmark/sbdl_gen.png"/>
