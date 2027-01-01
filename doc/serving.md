# Serving

Two servers, both optional. `pipeline/app.py` on the command line works as before.

- `server/server.py`: an http api over `pipeline/app.py`. A client uploads a point cloud with an SBDL and gets the IFC and the other stage outputs back.
- `pcd_to_seg_ml/pesn_server.py` keeps the PointEdgeSegNet checkpoint loaded on the gpu. `pcd_to_seg_ml` sends the points to it instead of starting the model for every file.

## Job server

```
pip install fastapi uvicorn python-multipart      # in environment.yml already
python server/server.py                           # http://127.0.0.1:8700, docs at /docs
python server/server.py --host 0.0.0.0 --port 8700 --workers 2
```

Settings are in `server/server_config.json`; relative paths are taken from the repository root.

| key | default | |
|---|---|---|
| `host`, `port` | 127.0.0.1, 8700 | `--host` and `--port` win |
| `workers` | 1 | jobs that run at the same time. `--workers` wins. each job is its own `app.py` process |
| `jobs_path` | ./output/jobs/ | one folder per job |
| `job_timeout` | 7200 | seconds, all pipelines of a job together |
| `max_upload_mb` | 4096 | |
| `pipeline_config` | ./pipeline/config.json | passed to `app.py`. `data_ext` there lists the input extensions the server accepts |
| `samples` | input/*/*_scan_to_bim.json | the SBDL files a job can name with `sample` |
| `sbdl_gen_config` | sbdl_gen/sbdl_gen_config.json | for jobs and `/sbdl` calls with a request in plain language |
| `api_key_env` | SCAN2BIM_API_KEY | when this environment variable is set, every call but `/health` needs the key in `X-API-Key` or `Authorization: Bearer`. without it the server is open, so keep it on 127.0.0.1 then |
| `python` | | interpreter for `app.py`, the one of the server when empty |
| `env` | {} | added to the environment of the stages, e.g. `{"PESN_SERVER": "http://127.0.0.1:8701"}` |

A job takes one point cloud (`file`) and one of

- `sbdl`: an SBDL file
- `sample`: the name of a sample folder under `input/`, e.g. `conference_room1`
- `request`: a request in plain language, turned into an SBDL by sbdl_gen before the job runs (`model` picks another LLM)

and `pipeline`, the pipeline key to run. It can be left out when the SBDL has one pipeline. Several keys, comma separated, run one after the other in that order, in the same output folder, so a later pipeline can read what an earlier one wrote through `$output_path/`.

```
# indoor walls, slabs and IFC with the sample SBDL
curl -F file=@room.pcd -F sample=conference_room1 -F pipeline=pipeline.indoor_rule localhost:8700/jobs
# point labels first, then the indoor pipeline that reads them
curl -F file=@room.pcd -F sample=conference_room1 -F pipeline=pipeline.pesn_local,pipeline.indoor_ml localhost:8700/jobs
# own SBDL
curl -F file=@site.las -F sbdl=@site_scan_to_bim.json -F pipeline=pipeline.outdoor_ndsm localhost:8700/jobs
# plain language
curl -F file=@room.pcd -F "request=indoor walls, floor and ceiling to IFC, no tables as slabs" localhost:8700/jobs

curl localhost:8700/jobs/<id>                     # status, stage exit codes and seconds
curl localhost:8700/jobs/<id>/log                 # last lines of the app.py output
curl localhost:8700/jobs/<id>/files               # output files
curl -O localhost:8700/jobs/<id>/files/room/geo_to_bim_indoor/geo_to_bim_indoor.ifc
curl -o result.zip localhost:8700/jobs/<id>/archive
```

| call | |
|---|---|
| `GET /health` | job counts by state, workers, mean job seconds |
| `GET /pipelines` | sample SBDL files with their pipelines and stages |
| `POST /sbdl` | `request` (and `name`, `model`) to SBDL with sbdl_gen, with the attempts and errors |
| `POST /sbdl/validate` | checks an uploaded SBDL against the stage programs |
| `POST /jobs` | new job, answers with the job record |
| `GET /jobs` | all jobs, `?status=running` filters |
| `GET /jobs/{id}` | job record |
| `GET /jobs/{id}/log` | `?tail=200` lines of `run.log` |
| `GET /jobs/{id}/files`, `GET /jobs/{id}/files/{path}` | output files and one of them |
| `GET /jobs/{id}/archive` | zip of the output folder, once the job finished |
| `POST /jobs/{id}/cancel` | stops the job and its stage processes |
| `DELETE /jobs/{id}` | cancels and removes the job folder |

A job is `queued`, `running`, `done`, `failed` or `cancelled`. Its folder `<jobs_path>/<id>/` holds `input/`, `output/<input name>/` (the same layout as `app.py --output_path`), the SBDL, `run.log`, `sbdl_gen_log.json` for a request and `job.json`. `job.json` has the times, the state, the error and every stage with its pipeline, exit code and seconds, read from the `pipeline_log.json` that `app.py` writes. `<jobs_path>/server_log.jsonl` has one line per queued, started, finished or cancelled job.

When the server starts it reads the job folders again: queued jobs run, a job that was running is marked failed.

## PESN server

```
PESN_ROOT=/path/to/point_edge_seg_net /path/to/pesn/python pcd_to_seg_ml/pesn_server.py --model model_pesn_room.json --port 8701 --log pesn_server_log.jsonl
PESN_SERVER=http://127.0.0.1:8701 python pipeline/app.py --input_path "./input/conference_room1/*.pcd" --stage pesn_local
```

In the pesn docker image (`docker/build_docker_pesn`) the server runs with

```
docker run --gpus all -p 8701:8701 -v $(pwd):/pcd_pl pesn_gpu python /pcd_pl/pcd_to_seg_ml/pesn_server.py --model model_pesn_room.json --host 0.0.0.0
```

and the stages then need no gpu, torch or docker, only the url: `PESN_SERVER`, `"server"` in the model file, or `env` of the job server. `GET /health` answers with the checkpoint, device, class names and request count; `POST /predict` takes an npz with `points` and `rgb` and answers with an npz of `labels`. Requests reach the gpu one at a time. `--log` gets one json line per request with points, blocks, queue wait and seconds.

## Measured

`benchmark/bench_serving.py` (settings in `bench_serving.json`), January 2027, one aarch64 machine with an NVIDIA GB10, nothing else on the gpu.

pcd_to_seg_ml with `model_pesn_room.json` on the 16 S3DIS Area 5 rooms of the indoor benchmark, with the model started for every room and with the PESN server. The stage time is the whole `pcd_to_seg_ml` process as the pipeline starts it.

| | started per room | PESN server |
|---|---|---|
| stage seconds per room | 10.3 | 5.8 |
| inference seconds per room | 9.2 | 4.7 |
| overall accuracy | 0.846 | 0.846 |
| mean IoU | 0.710 | 0.711 |

The server saves about 4.5 s per file: starting python, importing torch and PointEdgeSegNet and loading the checkpoint. It starts in 3 s and the first request after the start takes longer (cuda kernels), so the benchmark sends one before it measures. The labels are the same for 98.8 % of the points. The started model reads the points from a temporary las file with 1 mm coordinates and 16 bit colors, the server gets them as they are, and points on a voxel border can fall into the next voxel.

<img width="900" src="./benchmark/serving_pesn.png"/>

Job server, 8 `pipeline.indoor_rule` jobs on `conference_room1` sent at once. `app.py` alone takes 13.6 s for one.

| workers | jobs per minute | mean queue wait, s | mean run, s |
|---|---|---|---|
| 1 | 4.3 | 48.4 | 13.9 |
| 2 | 8.2 | 21.7 | 14.6 |
| 4 | 14.6 | 8.1 | 16.2 |

With one worker the server adds 0.3 s to a job. More workers raise the throughput almost in proportion until the cpu is shared; a job then runs a little longer. The last chart is `pipeline.pesn_local,pipeline.indoor_ml` through the job server, 4 jobs each: `pcd_to_seg_ml` on the 1.1 million points of `conference_room1` takes 28.3 s with the model started per job and 23.9 s with the PESN server. The whole job takes 75 to 79 s, most of it `pcd_to_seg`.

<img width="900" src="./benchmark/serving_jobs.png"/>
