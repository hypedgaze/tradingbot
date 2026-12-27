import {
  defineRailway,
  preserve,
  project,
  service,
  volume,
} from "railway/iac";

const marketData = volume("fno-market-data", {
  sizeMB: 1024,
});

const worker = service("fno-intelligence", {
  build: {
    builder: "DOCKERFILE",
    dockerfilePath: "Dockerfile",
  },
  start: "python -u live_alerts.py",
  healthcheck: "/health",
  healthcheckTimeout: 120,
  replicas: 1,
  volumeMounts: {
    "/data": {
      ...marketData,
      backupSchedules: ["DAILY"],
    },
  },
  env: {
    SAHI_API_KEY: preserve(),
    SAHI_API_SECRET: preserve(),
    SAHI_TOTP_SECRET: preserve(),
    TELEGRAM_BOT_TOKEN: preserve(),
    TELEGRAM_ADMIN_ID: preserve(),
    POLL_INTERVAL_SECONDS: "300",
    MARKET_TIME_ONLY: "true",
    LIVE_DB_PATH: "/data/market_data.db",
    RAILWAY_RUN_UID: "0",
  },
});

export default defineRailway(() =>
  project("fno-intelligence", {
    resources: [worker, marketData],
  }),
);
