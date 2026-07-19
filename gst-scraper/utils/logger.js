const fs = require("fs");
const path = require("path");
const dayjs = require("dayjs");

const LOG_DIR = path.join(__dirname, "..", "logs");
const LOG_FILE = path.join(LOG_DIR, "run.log");

function ensureLogDir() {
  if (!fs.existsSync(LOG_DIR)) {
    fs.mkdirSync(LOG_DIR, { recursive: true });
  }
}

function timestamp() {
  return dayjs().format("YYYY-MM-DD HH:mm:ss");
}

function write(level, message) {
  ensureLogDir();
  const line = `[${timestamp()}] [${level}] ${message}`;
  const colors = {
    INFO: "\x1b[36m",
    SUCCESS: "\x1b[32m",
    ERROR: "\x1b[31m",
    WARN: "\x1b[33m",
  };
  const reset = "\x1b[0m";
  const color = colors[level] || "";
  console.log(`${color}${line}${reset}`);
  fs.appendFileSync(LOG_FILE, `${line}\n`, "utf8");
}

const logger = {
  info(message) {
    write("INFO", message);
  },
  success(message) {
    write("SUCCESS", message);
  },
  error(message) {
    write("ERROR", message);
  },
  warn(message) {
    write("WARN", message);
  },
};

module.exports = { logger };
