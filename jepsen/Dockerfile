FROM clojure:temurin-21-lein-bookworm

RUN apt-get update && apt-get install -y --no-install-recommends \
    gnuplot graphviz iptables iproute2 openssh-client python3 curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /jepsen
COPY project.clj /jepsen/project.clj
RUN lein deps
COPY src /jepsen/src

ENTRYPOINT ["lein", "run", "test"]
