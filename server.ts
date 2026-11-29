import http from "node:http";

const PORT = Number(process.env.PORT || 3000);
const HOST = "0.0.0.0";
const BLANK_HTML = "<html><body></body></html>";

const server = http.createServer((_req, res) => {
  res.writeHead(200, { "Content-Type": "text/html; charset=utf-8" });
  res.end(BLANK_HTML);
});

server.listen(PORT, HOST, () => {
  console.log(`Health-check server listening on http://${HOST}:${PORT}`);
});
