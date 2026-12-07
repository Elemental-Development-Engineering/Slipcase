// A tiny fake OpenAI-compatible model server for the AI e2e project: a Node http server on loopback
// that answers POST /v1/chat/completions with one fixed extraction. Tests steer it over plain HTTP:
//   POST /__mode/ok | /__mode/fail   switch between a good answer and an HTTP 500
//   GET  /__count                    how many chat-completion requests it has received
import { createServer } from "node:http";

/** What the "model" read off the cover (an AiExtraction, api-contract 14.5). The ISBN is valid but nothing knows it. */
export const EXTRACTION = {
  title: { value: "The Glass Orchard", evidence: { text: "THE GLASS ORCHARD", location: "FRONT_COVER" }, certainty: "CLEARLY_VISIBLE" },
  type: { value: "BOOK", evidence: { text: "A Novel", location: "FRONT_COVER" }, certainty: "INFERRED" },
  creators: [{ name: "Mira Example", role: "AUTHOR", evidence: { text: "MIRA EXAMPLE", location: "FRONT_COVER" }, certainty: "CLEARLY_VISIBLE" }],
  identifiers: [{ scheme: "ISBN_13", raw_value: "978-0-00-000000-2", evidence: { text: "ISBN 978-0-00-000000-2", location: "BACK_COVER" }, certainty: "PARTLY_VISIBLE" }],
  formats: [{ code: "PAPERBACK", evidence: { text: "soft cover", location: "OTHER" }, certainty: "INFERRED" }],
  year: { value: 2009, evidence: { text: "(c) 2009", location: "BACK_COVER" }, certainty: "PARTLY_VISIBLE" },
  edition: null,
};

export function startFakeAi(port) {
  let mode = "ok";
  let count = 0;
  const server = createServer((req, res) => {
    const send = (status, body) => {
      res.writeHead(status, { "Content-Type": "application/json" });
      res.end(JSON.stringify(body));
    };
    req.resume();
    req.on("end", () => {
      const url = new URL(req.url ?? "/", "http://127.0.0.1");
      if (req.method === "POST" && url.pathname.startsWith("/__mode/")) {
        mode = url.pathname.slice("/__mode/".length);
        return send(200, { mode });
      }
      if (req.method === "GET" && url.pathname === "/__count") return send(200, { count });
      if (req.method === "POST" && url.pathname === "/v1/chat/completions") {
        count += 1;
        if (mode === "fail") return send(500, { error: { message: "the fake model is broken" } });
        return send(200, {
          id: "chatcmpl-e2e",
          object: "chat.completion",
          model: "fake-vision",
          choices: [{ index: 0, message: { role: "assistant", content: JSON.stringify(EXTRACTION) }, finish_reason: "stop" }],
        });
      }
      send(404, { error: "not found" });
    });
  });
  server.listen(port, "127.0.0.1");
  return server;
}
