FROM node:26-slim@sha256:715e55e4b84e4bb0ff48e49b398a848f08e55daed8eb6a0ea1839ae53bc57583

WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --omit=dev
COPY store.mjs usage.mjs policy.mjs pi-registry.mjs request-body.mjs oauth-ui.mjs server.mjs login.mjs \
  providers.mjs supported-providers.mjs ./

# The gateway's own private credential store lives here (mount a volume).
RUN mkdir -p /var/lib/cyclo-gateway && chown node:node /var/lib/cyclo-gateway

USER node
EXPOSE 8787
# serve:  docker run <image>
# login:  docker run -it <image> login.mjs <provider> [--api-key KEY]
ENTRYPOINT ["node"]
CMD ["server.mjs"]
