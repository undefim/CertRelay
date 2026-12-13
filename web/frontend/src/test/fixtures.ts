import type { Settings } from "../types/api";

export const DEFAULT_SETTINGS_FIXTURE: Settings = {
  webdav: { url: "", auth: "" },
  telegram: { botToken: "", chatId: "" },
  acme: { acmeHome: "/root/.acme.sh", stagingBase: "/tmp/acme_staging", defaultRenewDays: 30, defaultCa: "letsencrypt", accountEmail: "" },
  node: { publicBaseUrl: "https://ssl.example.com", batchSize: 3 },
};
