import "@testing-library/jest-dom/vitest";
import { cleanup } from "@testing-library/react";
import { afterEach } from "vitest";

afterEach(() => cleanup());

// jsdom does not implement isSecureContext; tests spy on this getter to flip it.
if (typeof window !== "undefined") {
  Object.defineProperty(window, "isSecureContext", { get: () => true, configurable: true });
}
