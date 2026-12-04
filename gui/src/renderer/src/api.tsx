import { createContext, useContext, type ReactNode } from "react";
import type { WardenApi } from "../../shared/api";

const ApiContext = createContext<WardenApi | null>(null);

/** Gives the screens the bridge: `window.warden` in the app, a fake in tests. */
export function ApiProvider({ api, children }: { api: WardenApi; children: ReactNode }) {
  return <ApiContext value={api}>{children}</ApiContext>;
}

export function useApi(): WardenApi {
  const api = useContext(ApiContext);
  if (api === null) throw new Error("useApi() needs an <ApiProvider>");
  return api;
}
