import "@fontsource-variable/figtree";
import "./styles.css";
import { lazy, StrictMode, Suspense } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter, Route, Routes } from "react-router";
import { Guard, Login, Members } from "./pages/Doors";
import { OrderPage, Orders } from "./pages/Orders";
import { Safely } from "./ui";
import { Checkout, CustomerAccount, Home, NotFound, RestaurantPage, Restaurants, Shop } from "./pages/Shop";

// Customers never download the apps of the other three roles.
const RestaurantApp = lazy(() => import("./pages/RestaurantApp").then((m) => ({ default: m.RestaurantApp })));
const RiderApp = lazy(() => import("./pages/RiderApp").then((m) => ({ default: m.RiderApp })));
const Ops = lazy(() => import("./pages/Ops").then((m) => ({ default: m.Ops })));

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <BrowserRouter>
      <Safely>
      <Suspense>
        <Routes>
          <Route element={<Shop />}>
            <Route path="/" element={<Home />} />
            <Route path="/restaurants" element={<Restaurants />} />
            <Route path="/restaurants/:id" element={<RestaurantPage />} />
            <Route path="/checkout" element={<Checkout />} />
            <Route path="/login" element={<Login />} />
            <Route path="/orders" element={<Members><Orders /></Members>} />
            <Route path="/orders/:id" element={<Members><OrderPage /></Members>} />
            <Route path="/account" element={<Members><CustomerAccount /></Members>} />
            <Route path="*" element={<NotFound />} />
          </Route>
          <Route path="/restaurant/*" element={<Guard role="RESTAURANT"><RestaurantApp /></Guard>} />
          <Route path="/rider/*" element={<Guard role="RIDER"><RiderApp /></Guard>} />
          <Route path="/ops/*" element={<Guard role="ADMIN"><Ops /></Guard>} />
        </Routes>
      </Suspense>
      </Safely>
    </BrowserRouter>
  </StrictMode>,
);
