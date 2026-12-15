# Free-threaded CPython (SCT-1399). The official python images have no free-threaded build, so the
# interpreter is uv-managed, under /opt/python, with the SCT packages in the /opt/venv it runs.
ARG BASE_IMAGE=debian:trixie-slim
ARG PYTHON_VERSION=3.15t

FROM $BASE_IMAGE AS apt_base
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update

# Add 3rd-party APT repositories.
FROM apt_base AS apt_repos
RUN apt-get install -y --no-install-recommends gnupg2 apt-transport-https curl ca-certificates
RUN install -m 0755 -d /etc/apt/keyrings

RUN curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc
RUN chmod a+r /etc/apt/keyrings/docker.asc
RUN echo \
  "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/debian \
  trixie stable" | tee -a /etc/apt/sources.list.d/docker.list

RUN echo 'deb [signed-by=/usr/share/keyrings/cloud.google.gpg] https://packages.cloud.google.com/apt cloud-sdk main' | tee -a /etc/apt/sources.list.d/google-cloud-sdk.list
RUN curl https://packages.cloud.google.com/apt/doc/apt-key.gpg -o /usr/share/keyrings/cloud.google.gpg
RUN chmod a+r /usr/share/keyrings/cloud.google.gpg

# Download, build and install Python packages.
FROM apt_base AS python_packages
ARG PYTHON_VERSION
ENV PIP_NO_CACHE_DIR=1
ENV UV_PYTHON_INSTALL_DIR=/opt/python UV_PROJECT_ENVIRONMENT=/opt/venv UV_PYTHON=$PYTHON_VERSION \
    UV_PYTHON_PREFERENCE=only-managed UV_NO_CACHE=1
ENV PATH=/opt/venv/bin:$PATH
RUN apt-get update
RUN apt-get install -y --no-install-recommends \
    ca-certificates \
    build-essential \
    cmake \
    libssl-dev \
    zlib1g-dev \
    libffi-dev \
    libev4 \
    libev-dev \
    patchelf \
    pkg-config \
    rustc \
    cargo
# rustc/cargo: cryptography ships abi3-only wheels, which a free-threaded interpreter can't load, so it builds from source.
ADD uv.lock  .
ADD pyproject.toml .
COPY --from=ghcr.io/astral-sh/uv:0.13.8 /uv /uvx /bin/
RUN uv python install $PYTHON_VERSION
RUN uv sync --frozen && uv pip install pip

# ssh2-python has no cp315 wheels, so uv builds it from source, against the system libcrypto that the ssl module uses too.
# libssh2 leaves OpenSSL errors on the per-thread error queue they then share, and ssl reports them as its own failures,
# e.g. "[OSSL_DECODER] unsupported" on HTTPS calls to cloud APIs.
# auditwheel bundles a private libcrypto copy into the wheel, as the PyPI wheels do. With a PyPI wheel this is a no-op.
RUN if [ ! -d "$(python -c 'import site; print(site.getsitepackages()[0])')/ssh2_python.libs" ]; then \
        pip wheel --no-deps --no-binary ssh2-python -w /tmp/ssh2-raw \
            "ssh2-python==$(python -c 'import importlib.metadata as m; print(m.version("ssh2-python"))')" && \
        uvx auditwheel@6.8.2 repair -w /tmp/ssh2-repaired /tmp/ssh2-raw/*.whl && \
        uv pip install --no-deps --reinstall /tmp/ssh2-repaired/*.whl && \
        rm -rf /tmp/ssh2-raw /tmp/ssh2-repaired; \
    fi

FROM $BASE_IMAGE
ARG KUBECTL_VERSION=1.34.2
ARG EKSCTL_VERSION=0.218.0
ARG HELM_VERSION=3.12.2
# Set by BuildKit (and Dagger) to amd64 or arm64.
ARG TARGETARCH
ENV PYTHONWARNINGS="ignore:unclosed ignore::SyntaxWarning" \
    PYTHONFAULTHANDLER=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH=/opt/venv/bin:$PATH
# The slim base has no CA bundle: install it before the HTTPS 3rd-party repositories are added.
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates && rm -rf /var/lib/apt/lists/*
COPY --from=apt_repos /etc/apt/keyrings/docker.asc /etc/apt/keyrings/docker.asc
COPY --from=apt_repos /etc/apt/sources.list.d/docker.list /etc/apt/sources.list.d/docker.list
COPY --from=apt_repos /usr/share/keyrings/cloud.google.gpg /usr/share/keyrings/cloud.google.gpg
COPY --from=apt_repos /etc/apt/sources.list.d/google-cloud-sdk.list /etc/apt/sources.list.d/google-cloud-sdk.list
# The google-cloud-sdk* names were transitional since 467.0.0 and have now been
# dropped from the cloud-sdk repo; google-cloud-cli* are the only ones published.
RUN DEBIAN_FRONTEND=noninteractive apt-get update && \
    apt-get install -y --no-install-recommends \
        google-cloud-cli \
        google-cloud-cli-gke-gcloud-auth-plugin \
        binutils \
        ca-certificates \
        curl \
        gettext \
        git \
        iproute2 \
        iptables \
        libnss-myhostname \
        openssh-client \
        rsync \
        sudo \
        unzip \
        zstd \
        wget \
        psmisc \
        procps \
        docker-ce-cli \
        docker-compose-plugin \
        libev4 \
        libev-dev && \
    apt-get clean && \
    rm -rf /var/lib/apt/lists/*
RUN curl -fsSLo /usr/local/bin/kubectl https://dl.k8s.io/release/v$KUBECTL_VERSION/bin/linux/$TARGETARCH/kubectl && \
    chmod +x /usr/local/bin/kubectl
RUN curl --silent --location "https://github.com/eksctl-io/eksctl/releases/download/v$EKSCTL_VERSION/eksctl_Linux_$TARGETARCH.tar.gz" | tar xz -C /tmp && \
    mv /tmp/eksctl /usr/local/bin
RUN curl --silent --location  "https://get.helm.sh/helm-v$HELM_VERSION-linux-$TARGETARCH.tar.gz" | tar xz -C /tmp && mv /tmp/linux-$TARGETARCH/helm /usr/local/bin
COPY --from=python_packages /opt/python /opt/python
COPY --from=python_packages /opt/venv /opt/venv
# python3 on PATH is the free-threaded venv one, through a script: a symlink outside /opt/venv would start
# the bare interpreter without the venv's packages. google-cloud-cli runs its bundled GIL-build Python,
# which aborts on PYTHON_GIL=0, so its commands are wrapped to run without that variable.
RUN for py in python3 python; do \
        printf '#!/bin/sh\nexec /opt/venv/bin/python "$@"\n' > /usr/local/bin/$py && chmod +x /usr/local/bin/$py; \
    done && \
    for cmd in gcloud gsutil bq; do \
        printf '#!/bin/sh\nexec env -u PYTHON_GIL /usr/bin/%s "$@"\n' "$cmd" > /usr/local/bin/$cmd && \
        chmod +x /usr/local/bin/$cmd; \
    done
# PYTHON_GIL=0 keeps the GIL off although scylla-driver, ssh2-python, grpcio and pyhdrh do not declare
# free-threading support. Set last: any GIL-build Python started with it aborts (e.g. apt postinst scripts).
ENV PYTHON_GIL=0
RUN /usr/local/bin/python3 -c 'import sys, yaml, cassandra.cluster; assert sys.version_info >= (3, 15) and not sys._is_gil_enabled(), sys.version' && \
    gcloud --version > /dev/null
