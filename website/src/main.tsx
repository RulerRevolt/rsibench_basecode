import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import App from "./App";
import { startReveal } from "./lib/reveal";
import "./styles.css";

startReveal();

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
