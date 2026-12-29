FROM postgres:17@sha256:00bac32e99d4924150fa2a55aa5ae7ef0cea493b04f9484af55219ca20152a57 AS database
RUN rm /usr/local/bin/gosu
COPY database.sh pg_hba.conf /etc/tracer/
USER postgres

FROM nginxinc/nginx-unprivileged:alpine-slim@sha256:a8cb0f33d51fa107c96fd2bd3a71aaf564ec131e9d2bdf8700944f0ed8b170d7 AS ingress
USER root
RUN apk upgrade --no-cache
USER 101
COPY ingress.conf /etc/nginx/conf.d/default.conf

FROM ingress AS model-front
COPY model.conf /etc/nginx/conf.d/default.conf
