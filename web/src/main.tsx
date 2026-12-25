import "@fontsource-variable/bricolage-grotesque";
import "@fontsource-variable/figtree";
import "./styles.css";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter, Navigate, Route, Routes } from "react-router";
import { Customer } from "./pages/Customer";
import { DemoStage } from "./pages/DemoStage";
import { Landing } from "./pages/Landing";
import { Ops } from "./pages/Ops";
import { RestaurantApp } from "./pages/RestaurantApp";
import { RiderApp } from "./pages/RiderApp";
import { Guard } from "./pages/SignIn";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <BrowserRouter>
      <Routes>
        <Route path="/" element={<Landing />} />
        <Route path="/demo" element={<DemoStage />} />
        <Route path="/customer/*" element={<Guard role="CUSTOMER"><Customer /></Guard>} />
        <Route path="/restaurant/*" element={<Guard role="RESTAURANT"><RestaurantApp /></Guard>} />
        <Route path="/rider/*" element={<Guard role="RIDER"><RiderApp /></Guard>} />
        <Route path="/ops/*" element={<Guard role="ADMIN"><Ops /></Guard>} />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </BrowserRouter>
  </StrictMode>,
);
