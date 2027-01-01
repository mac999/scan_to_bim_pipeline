# image for pcd_to_seg_ml with the PointEdgeSegNet model files (framework pesn).
# the PESN checkout is pinned by PESN_COMMIT, so a model file always meets the code it was trained with
FROM pytorch/pytorch:2.7.1-cuda12.8-cudnn9-runtime

ARG PESN_REPO=https://github.com/mac999/point_edge_seg_net.git
ARG PESN_COMMIT=6528422486c48d393893258ee6e6a650555f9f6a

RUN apt-get update && apt-get install -y --no-install-recommends git libgl1 libgomp1 && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir torch_geometric \
    && pip install --no-cache-dir torch_cluster torch_scatter torch_sparse -f https://data.pyg.org/whl/torch-2.7.0+cu128.html
RUN pip install --no-cache-dir open3d "laspy[lazrs]" scikit-learn pandas tqdm matplotlib plyfile

RUN git clone $PESN_REPO /opt/point_edge_seg_net \
    && cd /opt/point_edge_seg_net && git checkout $PESN_COMMIT
ENV PESN_ROOT=/opt/point_edge_seg_net
