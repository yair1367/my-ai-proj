import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Dev: the React app runs on :5173 and proxies /api to the FastAPI server on :8000.
// (Start the API with ALLOWED_ORIGINS=http://localhost:5173 so the CSRF origin check passes.)
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: { "/api": "http://localhost:8000" },
  },
});
