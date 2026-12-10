import React from "react";
import ReactDOM from "react-dom/client";
import GenerationConsole from "./GenerationConsole";
import "../styles.css";
import "./console.css";

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <GenerationConsole />
  </React.StrictMode>,
);
