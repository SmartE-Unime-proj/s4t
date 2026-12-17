FROM node:20-slim
WORKDIR /app
COPY package.json ./
RUN npm install --omit=dev --no-audit --no-fund
COPY controllerSB.js ./
EXPOSE 9101
CMD ["node", "controllerSB.js"]
