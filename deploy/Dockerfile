FROM debian:trixie-slim
# tor: el Tor del panel (programa tor de Supervisor, deploy/tor-start); sin systemd, el servicio tor del sistema no arranca
# smbclient y python3-paramiko: la copia en el NAS (SMB/CIFS y SFTP), en espacio de usuario (sin montar nada)
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates openssl iproute2 python3 python3-cryptography python3-tomlkit supervisor procps bash xz-utils gpg smbclient python3-paramiko tor && rm -rf /var/lib/apt/lists/*
COPY atomic-market-amd64.tar.gz /tmp/package.tar.gz
RUN mkdir /opt/atomic-market && tar -xzf /tmp/package.tar.gz --strip-components=1 -C /opt/atomic-market && rm /tmp/package.tar.gz && ln -s /opt/atomic-market/bin/atomic_xmr /usr/local/bin/atomic_xmr && ln -s /opt/atomic-market/bin/atomic_xmr /usr/local/bin/asb && useradd --system --uid 10001 --home-dir /var/lib/atomic-market atomic-market && install -d -o atomic-market -m700 /var/lib/atomic-market
# monero-wallet-cli y monero-wallet-rpc del paquete oficial de Monero (firma y SHA-256 comprobados; si no cuadran, falla la construcción)
RUN python3 -I /opt/atomic-market/deploy/update.py monero-cli --strict
# simplex-chat del bot de avisos (versión y SHA-256 fijados; si no cuadran, falla la construcción)
RUN python3 -I /opt/atomic-market/deploy/update.py simplex --strict
USER atomic-market
ENV HOME=/var/lib/atomic-market
WORKDIR /var/lib/atomic-market
VOLUME ["/var/lib/atomic-market"]
ENTRYPOINT ["/bin/sh","/opt/atomic-market/deploy/start"]
