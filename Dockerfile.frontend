FROM node:22-alpine AS builder
WORKDIR /app
COPY package*.json ./
RUN npm ci
COPY tsconfig.json next.config.ts postcss.config.mjs ./
COPY types ./types
COPY components ./components
COPY app ./app
RUN npm run build

FROM node:22-alpine AS runner
WORKDIR /app
ENV NODE_ENV=production
COPY --from=builder /app/package*.json ./
COPY --from=builder /app/node_modules ./node_modules
COPY --from=builder /app/.next ./.next
COPY --from=builder /app/next.config.ts ./
EXPOSE 3000
CMD ["npm", "run", "start", "--", "-p", "3000"]
