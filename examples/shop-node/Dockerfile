FROM node:24-alpine
WORKDIR /app
ENV NODE_ENV=production NODE_NO_WARNINGS=1
COPY package.json jetvo-agent.ts server.ts ./
RUN mkdir -p /data && chown node:node /data
USER node
EXPOSE 7100
CMD ["node", "server.ts"]
