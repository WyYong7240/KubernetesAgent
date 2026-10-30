#!/usr/bin/env bash
# Dedicated short-lived test PKI. Never include these keys in a source/image archive.
set -euo pipefail
umask 077

if [ "$(id -u)" -ne 0 ]; then
  echo 'Run using sudo bash deploy/pr8-sandbox/setup-test-pki.sh' >&2
  exit 1
fi

pr8_pki=/root/pr8-sandbox-pki
pr8_config=/etc/pr8-sandbox
pr8_openssl=/usr/bin/openssl

if [ ! -x "$pr8_openssl" ]; then
  echo '/usr/bin/openssl is required' >&2
  exit 1
fi

# Refuse partial or complete existing installations; do not silently rotate trust.
if [ -e "$pr8_pki" ] || [ -e "$pr8_config/server.crt" ] || \
   [ -e "$pr8_config/server.key" ] || [ -e "$pr8_config/client-ca.crt" ]; then
  echo 'Existing PR8 PKI or server certificate found; stopped without overwriting.' >&2
  exit 1
fi

install -d -m 0700 "$pr8_pki" "$pr8_config"

"$pr8_openssl" req -x509 -newkey rsa:3072 -nodes -sha256 -days 30 \
  -keyout "$pr8_pki/ca.key" -out "$pr8_pki/ca.crt" \
  -subj '/CN=PR8 Sandbox Test CA' \
  -addext 'basicConstraints=critical,CA:TRUE' \
  -addext 'keyUsage=critical,keyCertSign,cRLSign'

cat > "$pr8_pki/server.ext" <<'EOF'
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
subjectAltName=IP:127.0.0.1,IP:192.168.3.221
EOF

"$pr8_openssl" req -new -newkey rsa:3072 -nodes -sha256 \
  -keyout "$pr8_pki/server.key" -out "$pr8_pki/server.csr" \
  -subj '/CN=PR8 Sandbox Runner'
"$pr8_openssl" x509 -req -sha256 -days 14 \
  -in "$pr8_pki/server.csr" -CA "$pr8_pki/ca.crt" -CAkey "$pr8_pki/ca.key" \
  -CAcreateserial -extfile "$pr8_pki/server.ext" -out "$pr8_pki/server.crt"

cat > "$pr8_pki/client.ext" <<'EOF'
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature
extendedKeyUsage=clientAuth
EOF

"$pr8_openssl" req -new -newkey rsa:3072 -nodes -sha256 \
  -keyout "$pr8_pki/client.key" -out "$pr8_pki/client.csr" \
  -subj '/CN=PR8 Control Plane Test Client'
"$pr8_openssl" x509 -req -sha256 -days 14 \
  -in "$pr8_pki/client.csr" -CA "$pr8_pki/ca.crt" -CAkey "$pr8_pki/ca.key" \
  -CAserial "$pr8_pki/ca.srl" -extfile "$pr8_pki/client.ext" -out "$pr8_pki/client.crt"

"$pr8_openssl" verify -CAfile "$pr8_pki/ca.crt" -purpose sslserver "$pr8_pki/server.crt"
"$pr8_openssl" verify -CAfile "$pr8_pki/ca.crt" -purpose sslclient "$pr8_pki/client.crt"
"$pr8_openssl" x509 -in "$pr8_pki/server.crt" -noout -checkip 127.0.0.1
"$pr8_openssl" x509 -in "$pr8_pki/server.crt" -noout -checkip 192.168.3.221

install -o root -g root -m 0600 "$pr8_pki/server.key" "$pr8_config/server.key"
install -o root -g root -m 0600 "$pr8_pki/server.crt" "$pr8_config/server.crt"
install -o root -g root -m 0600 "$pr8_pki/ca.crt" "$pr8_config/client-ca.crt"

echo '=== certificate validity (public metadata only) ==='
"$pr8_openssl" x509 -in "$pr8_pki/server.crt" -noout -subject -dates
"$pr8_openssl" x509 -in "$pr8_pki/client.crt" -noout -subject -dates
echo 'PR8_TEST_PKI_READY'
echo 'CA/client private keys remain under /root/pr8-sandbox-pki; never upload to chat or images.'
