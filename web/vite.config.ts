import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [react()],
  // `npm run dev` serves the pages and passes API calls to the running stack.
  server: { proxy: { "/api": "http://localhost:8000" } },
});
