# 阶段一：Node 20 构建 Vue 2.7 + Vue CLI 5 (Webpack 5) 静态资源
FROM node:20-alpine AS builder
WORKDIR /build

COPY frontend/package*.json ./
RUN npm ci --no-audit --no-fund || npm install --no-audit --no-fund

COPY frontend/ ./
RUN npm run build

# 阶段二：Nginx 1.27 生产静态托管 + 反向代理（SSE 零缓冲 / 50MB 上传 / SPA History 路由）
FROM nginx:1.27-alpine

ENV TZ=Asia/Shanghai
RUN apk add --no-cache tzdata curl \
    && cp /usr/share/zoneinfo/$TZ /etc/localtime \
    && echo $TZ > /etc/timezone

COPY frontend/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=builder /build/dist /usr/share/nginx/html

EXPOSE 80

HEALTHCHECK --interval=15s --timeout=3s --start-period=10s --retries=3 \
    CMD curl -fsS http://127.0.0.1/nginx-health || exit 1
