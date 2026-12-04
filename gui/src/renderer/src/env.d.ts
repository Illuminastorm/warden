import type { WardenApi } from "../../shared/api";

declare global {
  interface Window {
    /** Set by the preload (src/preload/index.ts). */
    warden: WardenApi;
  }
}
