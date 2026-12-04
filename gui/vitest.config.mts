import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

// Two projects: the bridge runs under Node, the screens under jsdom. Neither needs a
// display, Electron, a network or a model (AGENTS.md rule 3).
export default defineConfig({
  test: {
    projects: [
      {
        test: {
          name: "main",
          environment: "node",
          include: ["src/main/**/*.test.ts", "src/preload/**/*.test.ts", "src/shared/**/*.test.ts"],
        },
      },
      {
        plugins: [react()],
        test: {
          name: "renderer",
          environment: "jsdom",
          include: ["src/renderer/**/*.test.{ts,tsx}"],
          setupFiles: ["src/renderer/src/test/setup.ts"],
        },
      },
    ],
  },
});
