#!/bin/sh
# Generates a throwaway CA and a server certificate for the demo TLS cluster.
set -e
apk add --no-cache openssl >/dev/null
cd /certs
# Python 3.13+ verifies strictly (VERIFY_X509_STRICT): the CA needs key usage and the server
# certificate an authority key identifier. Certificates from older versions of this script lack
# them, so they are made again.
if [ -f redis.crt ] && openssl x509 -in ca.crt -noout -ext keyUsage 2>/dev/null | grep -q "Certificate Sign"; then
  echo "certs exist"; exit 0
fi
openssl genrsa -out ca.key 4096 2>/dev/null
openssl req -x509 -new -nodes -sha256 -key ca.key -days 3650 -subj "/CN=RCM Demo CA" \
  -addext "basicConstraints=critical,CA:TRUE" -addext "keyUsage=critical,keyCertSign,cRLSign" \
  -addext "subjectKeyIdentifier=hash" -out ca.crt
openssl genrsa -out redis.key 2048 2>/dev/null
cat > san.cnf <<CNF
[req]
distinguished_name=dn
[dn]
[ext]
subjectAltName=DNS:localhost,IP:127.0.0.1,IP:172.28.0.21,IP:172.28.0.22,IP:172.28.0.23,IP:172.28.0.24,IP:172.28.0.25,IP:172.28.0.26,DNS:redis-tls-1,DNS:redis-tls-2,DNS:redis-tls-3,DNS:redis-tls-4,DNS:redis-tls-5,DNS:redis-tls-6
keyUsage=digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth,clientAuth
subjectKeyIdentifier=hash
authorityKeyIdentifier=keyid
CNF
openssl req -new -key redis.key -subj "/CN=redis-tls" -config san.cnf -out redis.csr
openssl x509 -req -in redis.csr -CA ca.crt -CAkey ca.key -CAcreateserial -days 3650 -sha256 \
  -extfile san.cnf -extensions ext -out redis.crt 2>/dev/null
chmod 644 /certs/*   # demo only: lets the redis user read the key
echo "certs generated"
