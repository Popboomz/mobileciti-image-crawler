const fs = require("node:fs");
const fsp = require("node:fs/promises");
const path = require("node:path");
const readline = require("node:readline/promises");
const { stdin, stdout } = require("node:process");
const { spawn } = require("node:child_process");

const cheerio = require("cheerio");
const ExcelJS = require("exceljs");

const BASE_URL = "https://www.mobileciti.com.au";
const SITEMAP_URL = `${BASE_URL}/sitemap.xml`;
const USER_AGENT =
  "Mozilla/5.0 (compatible; MobilecitiScraper/1.0; +https://www.mobileciti.com.au)";

const ROOT_DIR = __dirname;
const STATE_DIR = path.join(ROOT_DIR, ".state");
const IMAGE_DIR = path.join(ROOT_DIR, "image");
const OUTPUT_DIR = path.join(ROOT_DIR, "output");
const SITEMAP_CACHE_PATH = path.join(STATE_DIR, "sitemap-cache.json");

const BRAND_CATEGORY_MAP = [
  { id: 45, label: "Mobile Phones" },
  { id: 55, label: "Tablets & eReader" },
  { id: 572, label: "Laptops & Computers" }
];

const ALLOWED_ROOT_CATEGORIES = new Set([
  "Mobile Phones",
  "Tablets & eReader",
  "Laptops & Computers"
]);

const VARIANT_EXCLUDED_TOKENS = new Set([
  "accessories",
  "accessory",
  "adapter",
  "adaptor",
  "airtag",
  "alpha",
  "amplify",
  "anti",
  "antimicrobial",
  "armour",
  "band",
  "battery",
  "bumper",
  "cable",
  "camera",
  "card",
  "case",
  "cases",
  "charger",
  "clear",
  "commuter",
  "cover",
  "covers",
  "crystal",
  "defender",
  "film",
  "folio",
  "frame",
  "glass",
  "guard",
  "halo",
  "holster",
  "invisiglass",
  "karat",
  "leather",
  "lens",
  "lumee",
  "magsafe",
  "magnet",
  "monaco",
  "mount",
  "opticshield",
  "otterbox",
  "palace",
  "panzerglass",
  "pelican",
  "premium",
  "privacy",
  "protector",
  "protectors",
  "reawaken",
  "ripple",
  "screen",
  "shield",
  "silicone",
  "sling",
  "speaker",
  "stand",
  "strap",
  "stylus",
  "symmetry",
  "touch",
  "trusted",
  "wallet"
]);

const VARIANT_HINT_TOKENS = new Set([
  "alpine",
  "as",
  "beige",
  "black",
  "blue",
  "box",
  "bronze",
  "brown",
  "burgundy",
  "charcoal",
  "cobalt",
  "coral",
  "cream",
  "damaged",
  "excellent",
  "gold",
  "good",
  "graphite",
  "gray",
  "green",
  "grey",
  "lavender",
  "lilac",
  "midnight",
  "mint",
  "navy",
  "new",
  "olive",
  "open",
  "pacific",
  "pearl",
  "pink",
  "purple",
  "red",
  "refur",
  "refurbished",
  "renewed",
  "rose",
  "sierra",
  "silver",
  "sky",
  "space",
  "starlight",
  "titanium",
  "ultramarine",
  "unactivated",
  "violet",
  "white",
  "yellow"
]);

const CONDITION_TOKENS = new Set([
  "as",
  "box",
  "condition",
  "demo",
  "excellent",
  "fair",
  "good",
  "new",
  "open",
  "refur",
  "refurbished",
  "renewed",
  "unactivated"
]);

const MAX_REQUEST_RETRIES = Number.parseInt(
  process.env.MC_MAX_REQUEST_RETRIES || "4",
  10
);
const HTML_DELAY_MS = Number.parseInt(
  process.env.MC_HTML_DELAY_MS || "5000",
  10
);
const IMAGE_DELAY_MS = Number.parseInt(
  process.env.MC_IMAGE_DELAY_MS || "300",
  10
);
const PRODUCT_ATTEMPT_LIMIT = Number.parseInt(
  process.env.MC_PRODUCT_ATTEMPT_LIMIT || "3",
  10
);
const SITEMAP_CACHE_TTL_MS = 24 * 60 * 60 * 1000;

let lastHtmlRequestAt = 0;
let lastImageRequestAt = 0;

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function normalizeText(value) {
  return String(value || "")
    .replace(/\u00a0/g, " ")
    .replace(/&amp;/g, "&")
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/\s+/g, " ")
    .trim();
}

function slugify(value) {
  return normalizeText(value)
    .toLowerCase()
    .normalize("NFKD")
    .replace(/[^\w\s-]/g, " ")
    .replace(/_/g, " ")
    .replace(/\s+/g, "-")
    .replace(/-+/g, "-")
    .replace(/^-|-$/g, "");
}

function tokenize(value) {
  return slugify(value)
    .split("-")
    .map((token) => token.trim())
    .filter(Boolean);
}

function sanitizePathSegment(value, fallback = "unknown") {
  const cleaned = normalizeText(value)
    .replace(/[<>:"/\\|?*\u0000-\u001f]/g, " ")
    .replace(/\s+/g, " ")
    .trim()
    .replace(/[. ]+$/g, "");
  return cleaned || fallback;
}

function sanitizeFileStem(value, fallback = "file") {
  return sanitizePathSegment(value, fallback)
    .replace(/\s+/g, "_")
    .slice(0, 180);
}

function timestampForFile(date = new Date()) {
  const pad = (value) => String(value).padStart(2, "0");
  return [
    date.getFullYear(),
    pad(date.getMonth() + 1),
    pad(date.getDate())
  ].join("") +
    "_" +
    [pad(date.getHours()), pad(date.getMinutes()), pad(date.getSeconds())].join("");
}

function createStateFilename(mode, query) {
  return `${mode}_${sanitizeFileStem(query, "query").toLowerCase()}.json`;
}

function unique(values) {
  return [...new Set(values.filter(Boolean))];
}

function removePendingValue(state, url) {
  state.pendingProducts = state.pendingProducts.filter((value) => value !== url);
}

function addPendingValue(state, url) {
  if (
    !url ||
    state.pendingProducts.includes(url) ||
    state.completedProducts.includes(url) ||
    state.skippedProducts[url]
  ) {
    return;
  }
  state.pendingProducts.push(url);
}

function addPendingValuesFront(state, urls) {
  const filtered = [];
  for (const url of urls) {
    if (
      !url ||
      state.pendingProducts.includes(url) ||
      state.completedProducts.includes(url) ||
      state.skippedProducts[url]
    ) {
      continue;
    }
    filtered.push(url);
  }

  if (filtered.length > 0) {
    state.pendingProducts = [...filtered, ...state.pendingProducts];
  }
}

function addListingPage(state, url) {
  if (!state.pendingListingPages.includes(url) && !state.completedListingPages.includes(url)) {
    state.pendingListingPages.push(url);
  }
}

function canonicalCategoryName(value) {
  const normalized = normalizeText(value).toLowerCase();
  if (!normalized) {
    return "Unknown";
  }
  if (normalized.includes("mobile phone") || normalized === "android phones") {
    return "Mobile Phones";
  }
  if (normalized.includes("tablet") || normalized.includes("ereader") || normalized.includes("tablet & pcs")) {
    return "Tablets & eReader";
  }
  if (normalized.includes("laptop") || normalized.includes("computer") || normalized.includes("mac")) {
    return "Laptops & Computers";
  }
  if (normalized.includes("accessor")) {
    return "Accessories";
  }
  if (normalized.includes("wearable")) {
    return "Wearables";
  }
  if (normalized.includes("audio")) {
    return "Audio";
  }
  return normalizeText(value);
}

function isAllowedRootCategory(value) {
  return ALLOWED_ROOT_CATEGORIES.has(canonicalCategoryName(value));
}

function compareNormalized(a, b) {
  return slugify(a) === slugify(b);
}

function pathBasenameFromUrl(url) {
  try {
    const parsed = new URL(url);
    const parts = parsed.pathname.split("/").filter(Boolean);
    return parts[parts.length - 1] || "";
  } catch {
    return "";
  }
}

function slugHasStorageToken(slug) {
  return slug
    .split("-")
    .some((token) => /^\d+(gb|tb|mb)$/i.test(token));
}

function isLikelyVariantSuffix(currentSlug, suffix) {
  const tokens = suffix.split("-").filter(Boolean);
  if (tokens.length === 0) {
    return false;
  }

  if (tokens.some((token) => VARIANT_EXCLUDED_TOKENS.has(token))) {
    return false;
  }

  const suffixHasStorage = tokens.some((token) => /^\d+(gb|tb|mb)$/i.test(token));
  const currentHasStorage = slugHasStorageToken(currentSlug);
  const hasVariantHint = tokens.some((token) => VARIANT_HINT_TOKENS.has(token));

  return suffixHasStorage || currentHasStorage || hasVariantHint;
}

function findVariantUrlsForParent(detail, sitemap) {
  const currentSlug = slugify(pathBasenameFromUrl(detail.url));
  if (!currentSlug || !sitemap || !Array.isArray(sitemap.productUrls)) {
    return [];
  }

  const prefix = `${currentSlug}-`;
  const candidates = [];

  for (const url of sitemap.productUrls) {
    const slug = slugify(pathBasenameFromUrl(url));
    if (!slug || slug === currentSlug || !slug.startsWith(prefix)) {
      continue;
    }

    const suffix = slug.slice(prefix.length);
    if (!isLikelyVariantSuffix(currentSlug, suffix)) {
      continue;
    }

    candidates.push(url);
  }

  return unique(candidates);
}

function isExpandableParentProduct(detail, sitemap) {
  if (!detail || normalizeText(detail.color).toLowerCase() !== "unknown") {
    return [];
  }

  return findVariantUrlsForParent(detail, sitemap);
}

function isPathInside(parentPath, targetPath) {
  const relative = path.relative(parentPath, targetPath);
  return relative === "" || (!relative.startsWith("..") && !path.isAbsolute(relative));
}

async function removeDirectoryIfSafe(targetPath) {
  if (!targetPath) {
    return;
  }

  const resolvedTarget = path.resolve(targetPath);
  const resolvedImageRoot = path.resolve(IMAGE_DIR);
  if (!isPathInside(resolvedImageRoot, resolvedTarget)) {
    return;
  }

  await fsp.rm(resolvedTarget, {
    recursive: true,
    force: true
  });
}

function buildImageDirectory(brand, modelFolderName, color) {
  const brandFolder = sanitizePathSegment(brand, "unknown");
  const modelFolder = sanitizePathSegment(modelFolderName, "unknown");
  const colorFolder = sanitizePathSegment(color, "unknown");
  return path.join(IMAGE_DIR, brandFolder, modelFolder, colorFolder);
}

function getUniqueDestinationPath(filePath) {
  if (!fs.existsSync(filePath)) {
    return filePath;
  }

  const parsed = path.parse(filePath);
  let counter = 2;
  let nextPath = path.join(parsed.dir, `${parsed.name}-${counter}${parsed.ext}`);
  while (fs.existsSync(nextPath)) {
    counter += 1;
    nextPath = path.join(parsed.dir, `${parsed.name}-${counter}${parsed.ext}`);
  }
  return nextPath;
}

async function removeEmptyParentDirs(startDir, stopDir) {
  let currentDir = path.resolve(startDir);
  const resolvedStop = path.resolve(stopDir);

  while (currentDir !== resolvedStop && isPathInside(resolvedStop, currentDir)) {
    try {
      const entries = await fsp.readdir(currentDir);
      if (entries.length > 0) {
        break;
      }
      await fsp.rmdir(currentDir);
      currentDir = path.dirname(currentDir);
    } catch {
      break;
    }
  }
}

async function normalizeExistingProductDirectories(state, statePath) {
  let changed = false;

  for (const detail of Object.values(state.productsByUrl)) {
    const desiredColor = extractColorFromProductName(detail.name) || normalizeText(detail.color) || "unknown";
    const desiredModelFolderName = extractBaseModelFolderName(detail.name, desiredColor);
    const desiredImageDirectory = buildImageDirectory(
      detail.brand,
      desiredModelFolderName,
      desiredColor
    );

    const currentImageDirectory = detail.imageDirectory
      ? path.resolve(detail.imageDirectory)
      : null;
    const resolvedDesiredDirectory = path.resolve(desiredImageDirectory);

    if (detail.color !== desiredColor) {
      detail.color = desiredColor;
      changed = true;
    }

    detail.modelFolderName = desiredModelFolderName;

    if (
      currentImageDirectory &&
      currentImageDirectory !== resolvedDesiredDirectory &&
      isPathInside(IMAGE_DIR, currentImageDirectory)
    ) {
      await fsp.mkdir(resolvedDesiredDirectory, { recursive: true });
      const entries = await fsp.readdir(currentImageDirectory, { withFileTypes: true }).catch(() => []);
      const expectedStems = new Set(
        (detail.images || []).map((image) =>
          sanitizeFileStem(image.caption || `image-${image.index}`, `image-${image.index}`)
        )
      );

      for (const entry of entries) {
        if (!entry.isFile()) {
          continue;
        }

        const parsedEntry = path.parse(entry.name);
        const matchesDetail =
          expectedStems.size === 0 ||
          [...expectedStems].some(
            (stem) => parsedEntry.name === stem || parsedEntry.name.startsWith(`${stem}-`)
          );

        if (!matchesDetail) {
          continue;
        }

        const sourcePath = path.join(currentImageDirectory, entry.name);
        const targetPath = getUniqueDestinationPath(path.join(resolvedDesiredDirectory, entry.name));
        await fsp.rename(sourcePath, targetPath).catch(async () => {
          await fsp.copyFile(sourcePath, targetPath);
          await fsp.unlink(sourcePath);
        });

        if (state.downloadedImages[sourcePath]) {
          state.downloadedImages[targetPath] = state.downloadedImages[sourcePath];
          delete state.downloadedImages[sourcePath];
        }
      }

      await removeEmptyParentDirs(currentImageDirectory, IMAGE_DIR);
      changed = true;
    }

    if (detail.imageDirectory !== desiredImageDirectory) {
      detail.imageDirectory = desiredImageDirectory;
      changed = true;
    }
  }

  if (changed) {
    await saveState(statePath, state);
  }
}

async function migrateStateForVariantParents(state, statePath, sitemap) {
  let changed = false;
  const existingEntries = Object.entries(state.productsByUrl);

  for (const [url, detail] of existingEntries) {
    const variantUrls = isExpandableParentProduct(detail, sitemap);
    if (variantUrls.length === 0) {
      continue;
    }

    delete state.productsByUrl[url];
    state.completedProducts = state.completedProducts.filter((value) => value !== url);
    state.failedProducts[url] = undefined;
    delete state.failedProducts[url];
    state.skippedProducts[url] = {
      reason: `Expanded parent product into ${variantUrls.length} variant detail pages`,
      at: new Date().toISOString()
    };

    state.discoveredProductUrls = unique([...state.discoveredProductUrls, ...variantUrls]);
    addPendingValuesFront(state, variantUrls);

    if (detail.imageDirectory && path.basename(detail.imageDirectory).toLowerCase() === "unknown") {
      await removeDirectoryIfSafe(detail.imageDirectory);
      for (const filePath of Object.keys(state.downloadedImages)) {
        if (isPathInside(detail.imageDirectory, filePath)) {
          delete state.downloadedImages[filePath];
        }
      }
    }

    changed = true;
  }

  if (changed) {
    await saveState(statePath, state);
  }
}

function productLikelyMatchesQuery(url, query) {
  const slug = slugify(pathBasenameFromUrl(url));
  const querySlug = slugify(query);
  if (!slug || !querySlug) {
    return false;
  }
  if (
    slug === querySlug ||
    slug.startsWith(`${querySlug}-`) ||
    slug.endsWith(`-${querySlug}`) ||
    slug.includes(`-${querySlug}-`)
  ) {
    return true;
  }
  const slugTokens = new Set(tokenize(slug));
  const queryTokens = tokenize(query);
  return queryTokens.every((token) => token.length < 2 || slugTokens.has(token));
}

function detailMatchesQuery(detail, query) {
  const haystackTokens = new Set(
    tokenize(
      [detail.name, detail.url, detail.modelCode, detail.modelFolderName]
        .filter(Boolean)
        .join(" ")
    )
  );
  const queryTokens = tokenize(query).filter((token) => token.length > 0);
  return queryTokens.every((token) => haystackTokens.has(token));
}

function detailMatchesBrand(detail, query) {
  return compareNormalized(detail.brand, query);
}

function fileExistsAndNonEmpty(targetPath) {
  try {
    const stats = fs.statSync(targetPath);
    return stats.isFile() && stats.size > 0;
  } catch {
    return false;
  }
}

async function ensureDirectories() {
  await fsp.mkdir(STATE_DIR, { recursive: true });
  await fsp.mkdir(IMAGE_DIR, { recursive: true });
  await fsp.mkdir(OUTPUT_DIR, { recursive: true });
}

async function loadJsonIfExists(filePath) {
  try {
    const raw = await fsp.readFile(filePath, "utf8");
    return JSON.parse(raw);
  } catch (error) {
    if (error && error.code === "ENOENT") {
      return null;
    }
    throw error;
  }
}

async function writeJson(filePath, value) {
  const tempPath = `${filePath}.tmp`;
  await fsp.writeFile(tempPath, `${JSON.stringify(value, null, 2)}\n`, "utf8");
  await fsp.rename(tempPath, filePath);
}

function createEmptyState(mode, query) {
  return {
    version: 1,
    mode,
    query,
    querySlug: slugify(query),
    createdAt: new Date().toISOString(),
    updatedAt: new Date().toISOString(),
    discoveryComplete: false,
    discoveredProductUrls: [],
    pendingProducts: [],
    completedProducts: [],
    pendingListingPages: [],
    completedListingPages: [],
    productsByUrl: {},
    skippedProducts: {},
    failedProducts: {},
    productAttempts: {},
    downloadedImages: {},
    meta: {}
  };
}

function hydrateState(state, mode, query) {
  const hydrated = state || createEmptyState(mode, query);
  hydrated.version = 1;
  hydrated.mode = mode;
  hydrated.query = query;
  hydrated.querySlug = slugify(query);
  hydrated.discoveryComplete = Boolean(hydrated.discoveryComplete);
  hydrated.discoveredProductUrls = Array.isArray(hydrated.discoveredProductUrls)
    ? unique(hydrated.discoveredProductUrls)
    : [];
  hydrated.pendingProducts = Array.isArray(hydrated.pendingProducts)
    ? unique(hydrated.pendingProducts)
    : [];
  hydrated.completedProducts = Array.isArray(hydrated.completedProducts)
    ? unique(hydrated.completedProducts)
    : [];
  hydrated.pendingListingPages = Array.isArray(hydrated.pendingListingPages)
    ? unique(hydrated.pendingListingPages)
    : [];
  hydrated.completedListingPages = Array.isArray(hydrated.completedListingPages)
    ? unique(hydrated.completedListingPages)
    : [];
  hydrated.productsByUrl = hydrated.productsByUrl || {};
  hydrated.skippedProducts = hydrated.skippedProducts || {};
  hydrated.failedProducts = hydrated.failedProducts || {};
  hydrated.productAttempts = hydrated.productAttempts || {};
  hydrated.downloadedImages = hydrated.downloadedImages || {};
  hydrated.meta = hydrated.meta || {};
  return hydrated;
}

async function loadState(mode, query) {
  const filePath = path.join(STATE_DIR, createStateFilename(mode, query));
  const existing = await loadJsonIfExists(filePath);
  const state = hydrateState(existing || createEmptyState(mode, query), mode, query);

  return {
    filePath,
    state
  };
}

async function upgradeSavedStates(sitemap) {
  const files = await fsp.readdir(STATE_DIR, { withFileTypes: true }).catch(() => []);

  for (const entry of files) {
    if (
      !entry.isFile() ||
      path.extname(entry.name).toLowerCase() !== ".json" ||
      entry.name === path.basename(SITEMAP_CACHE_PATH)
    ) {
      continue;
    }

    const statePath = path.join(STATE_DIR, entry.name);
    const rawState = await loadJsonIfExists(statePath);
    if (!rawState || !rawState.mode || !rawState.query) {
      continue;
    }

    const state = hydrateState(rawState, rawState.mode, rawState.query);
    await migrateStateForVariantParents(state, statePath, sitemap);
    await normalizeExistingProductDirectories(state, statePath);
  }
}

async function saveState(filePath, state) {
  state.updatedAt = new Date().toISOString();
  await writeJson(filePath, state);
}

async function throttleRequest(kind) {
  const now = Date.now();
  if (kind === "image") {
    const delta = now - lastImageRequestAt;
    if (delta < IMAGE_DELAY_MS) {
      await sleep(IMAGE_DELAY_MS - delta);
    }
    lastImageRequestAt = Date.now();
    return;
  }

  const delta = now - lastHtmlRequestAt;
  if (delta < HTML_DELAY_MS) {
    await sleep(HTML_DELAY_MS - delta);
  }
  lastHtmlRequestAt = Date.now();
}

async function runCurl(url, responseType) {
  return new Promise((resolve, reject) => {
    const curlExecutable = process.platform === "win32" ? "curl.exe" : "curl";
    const args = [
      "-L",
      "--http1.1",
      "--silent",
      "--show-error",
      "-A",
      USER_AGENT,
      url
    ];
    const child = spawn(curlExecutable, args, {
      stdio: ["ignore", "pipe", "pipe"]
    });

    const stdoutChunks = [];
    const stderrChunks = [];

    child.stdout.on("data", (chunk) => stdoutChunks.push(chunk));
    child.stderr.on("data", (chunk) => stderrChunks.push(chunk));

    child.on("error", reject);
    child.on("close", (code) => {
      if (code !== 0) {
        reject(
          new Error(
            `curl exited with code ${code}: ${Buffer.concat(stderrChunks).toString("utf8")}`
          )
        );
        return;
      }

      const buffer = Buffer.concat(stdoutChunks);
      resolve(responseType === "buffer" ? buffer : buffer.toString("utf8"));
    });
  });
}

async function fetchWithRetry(url, options = {}) {
  const {
    responseType = "text",
    kind = "html"
  } = options;
  let lastError = null;

  for (let attempt = 1; attempt <= MAX_REQUEST_RETRIES; attempt += 1) {
    await throttleRequest(kind);
    try {
      const response = await fetch(url, {
        redirect: "follow",
        headers: {
          "user-agent": USER_AGENT,
          "accept-language": "en-AU,en;q=0.9"
        }
      });

      if (!response.ok) {
        throw new Error(`HTTP ${response.status} ${response.statusText}`);
      }

      if (responseType === "buffer") {
        return Buffer.from(await response.arrayBuffer());
      }

      return await response.text();
    } catch (error) {
      lastError = error;
      if (attempt >= 2) {
        try {
          const fallback = await runCurl(url, responseType);
          return fallback;
        } catch (curlError) {
          lastError = curlError;
        }
      }

      if (attempt < MAX_REQUEST_RETRIES) {
        await sleep(500 * 2 ** (attempt - 1));
      }
    }
  }

  throw new Error(`Request failed for ${url}: ${lastError ? lastError.message : "unknown error"}`);
}

function parseSitemap(xmlText) {
  const urlMatches = [...xmlText.matchAll(/<loc>([^<]+)<\/loc>/g)].map((match) =>
    normalizeText(match[1])
  );

  const brandPages = {};
  const productUrls = [];
  const ignoredFirstSegments = new Set([
    "404",
    "about",
    "accessories",
    "audio",
    "best-sellers",
    "blog",
    "brands",
    "cameras",
    "coming-soon",
    "contact",
    "drones",
    "gaming",
    "home-appliances",
    "laptops-computers",
    "mobile-phones",
    "networking",
    "new-arrivals",
    "prepaid-mobiles",
    "promotions",
    "refurbished",
    "sales-events",
    "scooters",
    "smart-home",
    "specials",
    "tablets-ereaders",
    "tech-gadgets",
    "wearables"
  ]);

  for (const url of urlMatches) {
    try {
      const parsed = new URL(url);
      const parts = parsed.pathname.split("/").filter(Boolean);
      if (parts.length === 2 && parts[0] === "brand") {
        brandPages[slugify(parts[1])] = url;
        continue;
      }

      if (parts.length !== 1) {
        continue;
      }

      if (ignoredFirstSegments.has(parts[0])) {
        continue;
      }

      productUrls.push(url);
    } catch {
      continue;
    }
  }

  return {
    fetchedAt: new Date().toISOString(),
    brandPages,
    productUrls: unique(productUrls)
  };
}

async function loadSitemapData() {
  const existing = await loadJsonIfExists(SITEMAP_CACHE_PATH);
  if (existing && existing.fetchedAt) {
    const age = Date.now() - new Date(existing.fetchedAt).getTime();
    if (Number.isFinite(age) && age < SITEMAP_CACHE_TTL_MS) {
      return existing;
    }
  }

  console.log("Refreshing sitemap cache...");
  const xmlText = await fetchWithRetry(SITEMAP_URL, {
    kind: "html",
    responseType: "text"
  });
  const parsed = parseSitemap(xmlText);
  await writeJson(SITEMAP_CACHE_PATH, parsed);
  return parsed;
}

function resolveQueryMode(input, sitemap) {
  const trimmed = normalizeText(input);
  const brandMatch = trimmed.match(/^brand\s+(.+)$/i);
  if (brandMatch) {
    return {
      mode: "brand",
      query: normalizeText(brandMatch[1])
    };
  }

  const modelMatch = trimmed.match(/^model\s+(.+)$/i);
  if (modelMatch) {
    return {
      mode: "model",
      query: normalizeText(modelMatch[1])
    };
  }

  const normalized = slugify(trimmed);
  if (sitemap.brandPages[normalized]) {
    return {
      mode: "brand",
      query: trimmed
    };
  }

  return {
    mode: "model",
    query: trimmed
  };
}

function extractProductLinks($, pageUrl, options = {}) {
  const { requiredText = "" } = options;
  const requiredSlug = slugify(requiredText);
  const requiredTokens = tokenize(requiredText);
  const links = new Set();
  const containers = [
    $(".column.main ol.products.list.items.product-items").first(),
    $("main ol.products.list.items.product-items").first(),
    $(".products.wrapper ol.products.list.items.product-items").first()
  ].filter((container) => container && container.length > 0);

  const scope = containers.length > 0 ? containers[0] : $(".column.main, main").first();

  scope.find("a.product-item-link").each((_, element) => {
    const href = normalizeText($(element).attr("href"));
    const linkText = normalizeText($(element).text());
    if (!href) {
      return;
    }
    if (requiredSlug) {
      const linkSlug = slugify(linkText);
      const matchesRequiredText =
        linkSlug.includes(requiredSlug) ||
        requiredTokens.every((token) => token.length < 2 || linkSlug.includes(token));
      if (!matchesRequiredText) {
        return;
      }
    }
    try {
      const absolute = new URL(href, pageUrl).toString();
      if (!absolute.startsWith(BASE_URL)) {
        return;
      }
      links.add(absolute);
    } catch {
      return;
    }
  });
  return [...links];
}

function extractNextPage($, pageUrl) {
  const relNext = normalizeText($('link[rel="next"]').attr("href"));
  if (relNext) {
    return relNext;
  }

  const anchorNext = normalizeText($("a.action.next").attr("href"));
  if (anchorNext) {
    try {
      return new URL(anchorNext, pageUrl).toString();
    } catch {
      return null;
    }
  }
  return null;
}

async function discoverBrandProducts(task, sitemap, state, statePath) {
  const brandSlug = slugify(task.query);
  const brandUrl = sitemap.brandPages[brandSlug];
  state.meta.brandSlug = brandSlug;
  state.meta.brandPageUrl = brandUrl || null;

  if (!brandUrl) {
    state.meta.brandPageFound = false;
    console.log(`No brand page found for "${task.query}", falling back to sitemap product URLs.`);
    const fallbackMatches = sitemap.productUrls.filter((url) =>
      productLikelyMatchesQuery(url, task.query)
    );
    for (const url of fallbackMatches) {
      if (!state.discoveredProductUrls.includes(url)) {
        state.discoveredProductUrls.push(url);
      }
      addPendingValue(state, url);
    }
    state.discoveryComplete = true;
    await saveState(statePath, state);
    return;
  }

  state.meta.brandPageFound = true;

  if (state.pendingListingPages.length === 0 && state.completedListingPages.length === 0) {
    for (const category of BRAND_CATEGORY_MAP) {
      const url = new URL(brandUrl);
      url.searchParams.set("cat", String(category.id));
      addListingPage(state, url.toString());
    }
    await saveState(statePath, state);
  }

  while (state.pendingListingPages.length > 0) {
    const pageUrl = state.pendingListingPages.shift();
    if (!pageUrl || state.completedListingPages.includes(pageUrl)) {
      continue;
    }

    console.log(`Discovering listing: ${pageUrl}`);
    const html = await fetchWithRetry(pageUrl, {
      kind: "html",
      responseType: "text"
    });
    const $ = cheerio.load(html);
    const productLinks = extractProductLinks($, pageUrl, {
      requiredText: task.query
    });
    const nextPage = extractNextPage($, pageUrl);

    for (const productUrl of productLinks) {
      if (!state.discoveredProductUrls.includes(productUrl)) {
        state.discoveredProductUrls.push(productUrl);
      }
      addPendingValue(state, productUrl);
    }

    if (nextPage) {
      addListingPage(state, nextPage);
    }

    state.completedListingPages.push(pageUrl);
    await saveState(statePath, state);
  }

  state.discoveryComplete = true;
  await saveState(statePath, state);
}

async function discoverModelProducts(task, sitemap, state, statePath) {
  if (state.discoveryComplete) {
    return;
  }

  const matches = sitemap.productUrls.filter((url) => productLikelyMatchesQuery(url, task.query));
  const scored = matches
    .map((url) => {
      const slug = slugify(pathBasenameFromUrl(url));
      const querySlug = slugify(task.query);
      let score = 0;
      if (slug.includes(querySlug)) {
        score += 100;
      }
      for (const token of tokenize(task.query)) {
        if (slug.includes(token)) {
          score += 10;
        }
      }
      score -= Math.abs(slug.length - querySlug.length) / 10;
      return { url, score };
    })
    .sort((a, b) => b.score - a.score)
    .map((item) => item.url);

  state.discoveredProductUrls = unique([...state.discoveredProductUrls, ...scored]);
  for (const url of scored) {
    addPendingValue(state, url);
  }

  state.discoveryComplete = true;
  state.meta.modelCandidateCount = scored.length;
  await saveState(statePath, state);
}

function parseJsonLdBlocks($) {
  const results = [];

  $('script[type="application/ld+json"]').each((_, element) => {
    const raw = $(element).contents().text().trim();
    if (!raw) {
      return;
    }
    try {
      const parsed = JSON.parse(raw);
      if (Array.isArray(parsed)) {
        results.push(...parsed);
      } else {
        results.push(parsed);
      }
    } catch {
      return;
    }
  });

  return results;
}

function findJsonLdByType(blocks, typeName) {
  const stack = [...blocks];
  while (stack.length > 0) {
    const current = stack.shift();
    if (!current || typeof current !== "object") {
      continue;
    }
    const currentType = current["@type"];
    if (Array.isArray(currentType) && currentType.includes(typeName)) {
      return current;
    }
    if (currentType === typeName) {
      return current;
    }
    if (Array.isArray(current["@graph"])) {
      stack.push(...current["@graph"]);
    }
  }
  return null;
}

function extractKlaviyoCategories(html) {
  const match = html.match(/"Categories":(\[[^\]]*\])/);
  if (!match) {
    return [];
  }
  try {
    const parsed = JSON.parse(match[1]);
    return Array.isArray(parsed) ? parsed.map((value) => normalizeText(value)).filter(Boolean) : [];
  } catch {
    return [];
  }
}

function extractEcommCategory(html) {
  const match = html.match(/"ecomm_category":"([^"]+)"/);
  if (!match) {
    return [];
  }
  return match[1]
    .split("/")
    .map((value) => normalizeText(value))
    .filter(Boolean);
}

function extractGalleryImages(html) {
  const galleryMatch = html.match(
    /"mage\/gallery\/gallery"\s*:\s*\{[\s\S]*?"data"\s*:\s*(\[[\s\S]*?\])\s*,\s*"options"/
  );

  if (!galleryMatch) {
    return [];
  }

  try {
    const parsed = JSON.parse(galleryMatch[1]);
    return Array.isArray(parsed)
      ? parsed
          .map((item, index) => ({
            index: index + 1,
            full: normalizeText(item.full || item.img || item.thumb),
            caption: normalizeText(item.caption || `image-${index + 1}`)
          }))
          .filter((item) => item.full)
      : [];
  } catch {
    return [];
  }
}

function getProductOffer(productJson) {
  if (Array.isArray(productJson?.offers)) {
    return productJson.offers.find((offer) => offer && typeof offer === "object") || {};
  }
  return productJson?.offers && typeof productJson.offers === "object"
    ? productJson.offers
    : {};
}

function parsePriceValue(value) {
  if (value == null || value === "") {
    return null;
  }

  if (typeof value === "number") {
    return Number.isFinite(value) ? value : null;
  }

  const normalized = normalizeText(value).replace(/,/g, "");
  const match = normalized.match(/-?\d+(?:\.\d+)?/);
  if (!match) {
    return null;
  }

  const parsed = Number(match[0]);
  return Number.isFinite(parsed) ? parsed : null;
}

function extractDisplayedPrice($) {
  const selectors = [
    'meta[itemprop="price"]',
    '.price-box [data-price-type="finalPrice"] .price',
    '.price-box .price',
    '.product-info-price .price',
    '.price-wrapper'
  ];

  for (const selector of selectors) {
    const element = $(selector).first();
    if (!element.length) {
      continue;
    }

    const candidate =
      normalizeText(element.attr("content")) ||
      normalizeText(element.attr("data-price-amount")) ||
      normalizeText(element.text());
    const parsed = parsePriceValue(candidate);
    if (parsed != null) {
      return parsed;
    }
  }

  return null;
}

function extractStockText($, productJson) {
  const offer = getProductOffer(productJson);
  const availability = normalizeText(offer?.availability || "");
  if (availability) {
    const lastSegment = availability.split("/").pop();
    if (lastSegment) {
      return lastSegment;
    }
  }

  const stockText = normalizeText($(".stock .stock-content, .stock.available").first().text());
  return stockText || "";
}

function removeTrailingColorFromName(name, color) {
  if (!name) {
    return "";
  }
  const normalizedColor = normalizeText(color);
  if (!normalizedColor) {
    return normalizeText(name);
  }
  const suffixPattern = new RegExp(`\\s*-\\s*${normalizedColor.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}$`, "i");
  const stripped = normalizeText(name).replace(suffixPattern, "").trim();
  return stripped || normalizeText(name);
}

function looksLikeConditionPhrase(value) {
  const tokens = tokenize(value);
  return tokens.length > 0 && tokens.every((token) => CONDITION_TOKENS.has(token));
}

function extractColorFromProductName(productName) {
  const normalizedName = normalizeText(productName);
  if (!normalizedName) {
    return "";
  }

  const trailingMatch = normalizedName.match(/\s-\s([^-\]]+)$/);
  if (trailingMatch) {
    const trailingValue = normalizeText(trailingMatch[1]);
    if (trailingValue && !looksLikeConditionPhrase(trailingValue)) {
      return trailingValue;
    }
  }

  const cleanedName = normalizeText(
    normalizedName
      .replace(/\s*\[[^\]]+\]\s*/g, " ")
      .replace(
        /\s*-\s*(as new|excellent(?: condition)?|good|fair|demo as new|open box(?: as new)?|unactivated new|brand new|new)\s*$/i,
        ""
      )
  );

  const storageTailMatch = cleanedName.match(/\b\d+(gb|tb|mb)\b\s+(.+)$/i);
  if (storageTailMatch) {
    const storageTail = normalizeText(storageTailMatch[2]);
    if (storageTail && !looksLikeConditionPhrase(storageTail)) {
      return storageTail;
    }
  }

  return "";
}

function extractBaseModelFolderName(productName, color) {
  let baseName = removeTrailingColorFromName(productName, color)
    .replace(/\s*\[[^\]]+\]\s*$/g, "")
    .trim();

  const parenIndex = baseName.indexOf("(");
  if (parenIndex > 0) {
    baseName = baseName.slice(0, parenIndex).trim();
  }

  baseName = baseName
    .replace(/\s+\d+(gb|tb|mb)\b.*$/i, "")
    .replace(/\s+/g, " ")
    .trim();

  return baseName || removeTrailingColorFromName(productName, color) || normalizeText(productName);
}

function inferColor(productJson, productName) {
  const nameColor = extractColorFromProductName(productName);
  if (nameColor) {
    return nameColor;
  }

  const jsonColor = normalizeText(productJson?.color);
  if (jsonColor) {
    return jsonColor;
  }
  return "unknown";
}

function extractFeatureRows($) {
  const rows = [];
  const root = $('section[data-scroll-content="product-info"] .cms-content').first();
  if (!root.length) {
    return rows;
  }

  root.find("h1, h2, h3, h4, p, li").each((index, element) => {
    const text = normalizeText($(element).text());
    if (!text) {
      return;
    }
    rows.push({
      order: rows.length + 1,
      content: text
    });
  });

  return rows;
}

function extractSpecificationRows($) {
  const rows = [];
  $('section[data-scroll-content="specification"] table').each((_, table) => {
    const groupName =
      normalizeText($(table).find("thead td, thead th").first().text()) || "Specifications";

    $(table)
      .find("tbody tr")
      .each((__, row) => {
        const name = normalizeText($(row).find("th, td").first().text());
        const value = normalizeText($(row).find("td").last().text());
        if (!name || !value || name === value) {
          return;
        }
        rows.push({
          group: groupName,
          name,
          value
        });
      });
  });

  return rows;
}

function extractBoxItems($) {
  const items = [];
  $('section[data-scroll-content="whatinthebox"] li').each((_, element) => {
    const text = normalizeText($(element).text());
    if (text) {
      items.push({
        order: items.length + 1,
        content: text
      });
    }
  });
  return items;
}

async function scrapeProductDetail(url) {
  const html = await fetchWithRetry(url, {
    kind: "html",
    responseType: "text"
  });
  const $ = cheerio.load(html);
  const jsonLdBlocks = parseJsonLdBlocks($);
  const productJson = findJsonLdByType(jsonLdBlocks, "Product");
  const breadcrumbJson = findJsonLdByType(jsonLdBlocks, "BreadcrumbList");

  if (!productJson) {
    throw new Error("Product JSON-LD not found");
  }

  const breadcrumbItems = Array.isArray(breadcrumbJson?.itemListElement)
    ? breadcrumbJson.itemListElement
        .map((item) => normalizeText(item?.item?.name || item?.name))
        .filter(Boolean)
    : [];

  const breadcrumbCategories = breadcrumbItems.slice(0, -1);
  const klaviyoCategories = extractKlaviyoCategories(html);
  const ecommCategories = extractEcommCategory(html);

  const rootCategory =
    canonicalCategoryName(
      breadcrumbCategories[0] || klaviyoCategories[0] || ecommCategories[0] || "Unknown"
    );
  const extraCategories = unique([
    ...breadcrumbCategories.slice(1),
    ...klaviyoCategories.slice(1),
    ...ecommCategories.slice(1)
  ]);

  const brand = normalizeText(productJson?.brand?.name || productJson?.manufacturer || "");
  const productName = normalizeText(productJson?.name || $("h1.page-title span").first().text());
  const color = inferColor(productJson, productName);
  const modelFolderName = extractBaseModelFolderName(productName, color);
  const offer = getProductOffer(productJson);
  const modelCode =
    normalizeText(productJson?.model) ||
    normalizeText(
      extractSpecificationRows($).find((item) => compareNormalized(item.name, "Model"))?.value
    ) ||
    "";
  const sku = normalizeText(productJson?.sku || "");
  const gtin =
    normalizeText(productJson?.gtin13 || productJson?.gtin || productJson?.productID || "");
  const price = parsePriceValue(offer?.price) ?? extractDisplayedPrice($);
  const availability = extractStockText($, productJson);
  const features = extractFeatureRows($);
  const specifications = extractSpecificationRows($);
  const boxItems = extractBoxItems($);
  const images = extractGalleryImages(html);

  const detail = {
    url,
    name: productName,
    brand: brand || "unknown",
    color: color || "unknown",
    modelCode,
    modelFolderName: modelFolderName || productName || "unknown",
    sku,
    gtin,
    price,
    currency: normalizeText(offer?.priceCurrency || ""),
    availability,
    rootCategory,
    extraCategories,
    breadcrumbCategories,
    images,
    features,
    specifications,
    boxItems,
    imageDirectory: "",
    scrapedAt: new Date().toISOString()
  };

  detail.allowedCategory = isAllowedRootCategory(detail.rootCategory);
  return detail;
}

async function scrapeProductLiveFields(url) {
  const html = await fetchWithRetry(url, {
    kind: "html",
    responseType: "text"
  });
  const $ = cheerio.load(html);
  const jsonLdBlocks = parseJsonLdBlocks($);
  const productJson = findJsonLdByType(jsonLdBlocks, "Product");

  if (!productJson) {
    throw new Error("Product JSON-LD not found");
  }

  const offer = getProductOffer(productJson);
  const price = parsePriceValue(offer?.price) ?? extractDisplayedPrice($);

  return {
    url,
    price,
    currency: normalizeText(offer?.priceCurrency || $('meta[itemprop="priceCurrency"]').attr("content") || ""),
    availability: extractStockText($, productJson),
    scrapedAt: new Date().toISOString(),
    hasPrice: price != null
  };
}

async function downloadProductImages(detail, state, statePath) {
  const targetDir = buildImageDirectory(
    detail.brand,
    detail.modelFolderName,
    detail.color
  );

  await fsp.mkdir(targetDir, { recursive: true });
  detail.imageDirectory = targetDir;
  const reservedPaths = new Set();

  for (const image of detail.images) {
    const baseName = sanitizeFileStem(image.caption || `image-${image.index}`, `image-${image.index}`);
    let extension = ".jpg";
    try {
      extension = path.extname(new URL(image.full).pathname) || ".jpg";
    } catch {
      extension = ".jpg";
    }

    let suffix = 1;
    let destination = path.join(targetDir, `${baseName}${extension}`);
    while (reservedPaths.has(destination)) {
      suffix += 1;
      destination = path.join(targetDir, `${baseName}-${suffix}${extension}`);
    }

    while (fs.existsSync(destination) && !state.downloadedImages[destination]) {
      suffix += 1;
      destination = path.join(targetDir, `${baseName}-${suffix}${extension}`);
      while (reservedPaths.has(destination)) {
        suffix += 1;
        destination = path.join(targetDir, `${baseName}-${suffix}${extension}`);
      }
    }

    if (fileExistsAndNonEmpty(destination)) {
      state.downloadedImages[destination] = image.full;
      reservedPaths.add(destination);
      continue;
    }

    console.log(`  Downloading image: ${path.basename(destination)}`);
    const buffer = await fetchWithRetry(image.full, {
      kind: "image",
      responseType: "buffer"
    });
    await fsp.writeFile(destination, buffer);
    state.downloadedImages[destination] = image.full;
    reservedPaths.add(destination);
    await saveState(statePath, state);
  }
}

function markProductFailure(state, url, error) {
  const attempts = (state.productAttempts[url] || 0) + 1;
  state.productAttempts[url] = attempts;
  state.failedProducts[url] = {
    attempts,
    error: error.message,
    lastAttemptAt: new Date().toISOString()
  };
}

async function processProducts(task, state, statePath, sitemap) {
  const blockedThisRun = new Set();

  while (true) {
    const url = state.pendingProducts.find((value) => !blockedThisRun.has(value));
    if (!url) {
      break;
    }

    console.log(`Processing product: ${url}`);
    try {
      const detail = await scrapeProductDetail(url);

      if (!detail.allowedCategory) {
        state.skippedProducts[url] = {
          reason: `Disallowed category: ${detail.rootCategory}`,
          at: new Date().toISOString()
        };
        removePendingValue(state, url);
        await saveState(statePath, state);
        continue;
      }

      if (task.mode === "brand" && !detailMatchesBrand(detail, task.query)) {
        state.skippedProducts[url] = {
          reason: `Brand mismatch: ${detail.brand}`,
          at: new Date().toISOString()
        };
        removePendingValue(state, url);
        await saveState(statePath, state);
        continue;
      }

      if (task.mode === "model" && !detailMatchesQuery(detail, task.query)) {
        state.skippedProducts[url] = {
          reason: "Model query mismatch after detail validation",
          at: new Date().toISOString()
        };
        removePendingValue(state, url);
        await saveState(statePath, state);
        continue;
      }

      const variantUrls = isExpandableParentProduct(detail, sitemap);
      if (variantUrls.length > 0) {
        state.skippedProducts[url] = {
          reason: `Expanded parent product into ${variantUrls.length} variant detail pages`,
          at: new Date().toISOString()
        };
        state.discoveredProductUrls = unique([...state.discoveredProductUrls, ...variantUrls]);
        removePendingValue(state, url);
        addPendingValuesFront(state, variantUrls);
        await saveState(statePath, state);
        continue;
      }

      await downloadProductImages(detail, state, statePath);
      state.productsByUrl[url] = detail;
      removePendingValue(state, url);
      if (!state.completedProducts.includes(url)) {
        state.completedProducts.push(url);
      }
      delete state.productAttempts[url];
      delete state.failedProducts[url];
      await saveState(statePath, state);
    } catch (error) {
      markProductFailure(state, url, error);
      removePendingValue(state, url);
      if (state.productAttempts[url] < PRODUCT_ATTEMPT_LIMIT) {
        state.pendingProducts.push(url);
      } else {
        state.pendingProducts.push(url);
        blockedThisRun.add(url);
      }
      await saveState(statePath, state);
      console.error(`  Failed: ${error.message}`);
      if (state.productAttempts[url] >= PRODUCT_ATTEMPT_LIMIT) {
        console.error("  Product kept in pending list for future resume.");
      }
    }
  }
}

function autoSizeWorksheetColumns(worksheet) {
  worksheet.columns.forEach((column) => {
    let maxLength = 10;
    column.eachCell({ includeEmpty: true }, (cell) => {
      const value = cell.value == null ? "" : String(cell.value);
      maxLength = Math.max(maxLength, Math.min(60, value.length + 2));
    });
    column.width = maxLength;
  });
}

function columnNumberToLetter(value) {
  let current = value;
  let result = "";

  while (current > 0) {
    const remainder = (current - 1) % 26;
    result = String.fromCharCode(65 + remainder) + result;
    current = Math.floor((current - 1) / 26);
  }

  return result || "A";
}

function buildTaskLabel(mode, query) {
  return `${mode} ${query}`;
}

function createWorkbookSheets(options = {}) {
  const { includeSourceTasks = false } = options;
  const workbook = new ExcelJS.Workbook();
  const productsSheet = workbook.addWorksheet("products");
  const featuresSheet = workbook.addWorksheet("features");
  const specsSheet = workbook.addWorksheet("specifications");
  const boxSheet = workbook.addWorksheet("box_items");

  const productsColumns = [
    { header: "name", key: "name" },
    { header: "url", key: "url" },
    { header: "brand", key: "brand" },
    { header: "model_folder", key: "modelFolderName" },
    { header: "model_code", key: "modelCode" },
    { header: "color", key: "color" },
    { header: "sku", key: "sku" },
    { header: "gtin", key: "gtin" },
    { header: "price", key: "price" },
    { header: "currency", key: "currency" },
    { header: "availability", key: "availability" },
    { header: "root_category", key: "rootCategory" },
    { header: "extra_categories", key: "extraCategories" },
    { header: "image_directory", key: "imageDirectory" },
    { header: "image_count", key: "imageCount" },
    { header: "scraped_at", key: "scrapedAt" }
  ];

  const featuresColumns = [
    { header: "product_url", key: "productUrl" },
    { header: "product_name", key: "productName" },
    { header: "order", key: "order" },
    { header: "content", key: "content" }
  ];

  const specsColumns = [
    { header: "product_url", key: "productUrl" },
    { header: "product_name", key: "productName" },
    { header: "group", key: "group" },
    { header: "name", key: "name" },
    { header: "value", key: "value" }
  ];

  const boxColumns = [
    { header: "product_url", key: "productUrl" },
    { header: "product_name", key: "productName" },
    { header: "order", key: "order" },
    { header: "content", key: "content" }
  ];

  if (includeSourceTasks) {
    productsColumns.push({ header: "source_tasks", key: "sourceTasks" });
    featuresColumns.push({ header: "source_tasks", key: "sourceTasks" });
    specsColumns.push({ header: "source_tasks", key: "sourceTasks" });
    boxColumns.push({ header: "source_tasks", key: "sourceTasks" });
  }

  productsSheet.columns = productsColumns;
  featuresSheet.columns = featuresColumns;
  specsSheet.columns = specsColumns;
  boxSheet.columns = boxColumns;

  return {
    workbook,
    productsSheet,
    featuresSheet,
    specsSheet,
    boxSheet
  };
}

function appendWorkbookDetailRows(sheets, entry, options = {}) {
  const { includeSourceTasks = false } = options;
  const detail = entry.detail || entry;
  const sourceTasksText = entry.sourceTasksText || "";
  const sharedRowValues = includeSourceTasks ? { sourceTasks: sourceTasksText } : {};

  sheets.productsSheet.addRow({
    name: detail.name,
    url: detail.url,
    brand: detail.brand,
    modelFolderName: detail.modelFolderName,
    modelCode: detail.modelCode,
    color: detail.color,
    sku: detail.sku,
    gtin: detail.gtin,
    price: detail.price,
    currency: detail.currency,
    availability: detail.availability,
    rootCategory: detail.rootCategory,
    extraCategories: detail.extraCategories.join(" | "),
    imageDirectory: detail.imageDirectory,
    imageCount: detail.images.length,
    scrapedAt: detail.scrapedAt,
    ...sharedRowValues
  });

  for (const feature of detail.features) {
    sheets.featuresSheet.addRow({
      productUrl: detail.url,
      productName: detail.name,
      order: feature.order,
      content: feature.content,
      ...sharedRowValues
    });
  }

  for (const spec of detail.specifications) {
    sheets.specsSheet.addRow({
      productUrl: detail.url,
      productName: detail.name,
      group: spec.group,
      name: spec.name,
      value: spec.value,
      ...sharedRowValues
    });
  }

  for (const item of detail.boxItems) {
    sheets.boxSheet.addRow({
      productUrl: detail.url,
      productName: detail.name,
      order: item.order,
      content: item.content,
      ...sharedRowValues
    });
  }
}

async function saveWorkbook(workbook, worksheets, outputPath) {
  for (const worksheet of worksheets) {
    worksheet.views = [{ state: "frozen", ySplit: 1 }];
    worksheet.getRow(1).font = { bold: true };
    worksheet.autoFilter = {
      from: "A1",
      to: `${columnNumberToLetter(worksheet.columns.length)}1`
    };
    autoSizeWorksheetColumns(worksheet);
  }

  await workbook.xlsx.writeFile(outputPath);
  return outputPath;
}

async function writeWorkbookEntries(entries, outputPath, options = {}) {
  const sortedEntries = [...entries].sort((a, b) => {
    const left = a.detail || a;
    const right = b.detail || b;
    return left.name.localeCompare(right.name) || left.url.localeCompare(right.url);
  });
  const sheets = createWorkbookSheets(options);

  for (const entry of sortedEntries) {
    appendWorkbookDetailRows(sheets, entry, options);
  }

  return saveWorkbook(
    sheets.workbook,
    [sheets.productsSheet, sheets.featuresSheet, sheets.specsSheet, sheets.boxSheet],
    outputPath
  );
}

async function writeWorkbook(task, state, options = {}) {
  const fileLabel = options.fileLabel
    ? `_${sanitizeFileStem(options.fileLabel, "file")}`
    : "";
  const outputPath = path.join(
    OUTPUT_DIR,
    `${task.mode}_${sanitizeFileStem(task.query, "query").toLowerCase()}${fileLabel}_${timestampForFile()}.xlsx`
  );
  const entries = Object.values(state.productsByUrl).map((detail) => ({ detail }));
  return writeWorkbookEntries(entries, outputPath, options);
}

function buildCombinedWorkbookEntries(stateEntries) {
  const entriesByUrl = new Map();

  for (const stateEntry of stateEntries) {
    for (const [url, detail] of Object.entries(stateEntry.state.productsByUrl)) {
      if (!entriesByUrl.has(url)) {
        entriesByUrl.set(url, {
          detail,
          sourceTasks: new Set()
        });
      }

      entriesByUrl.get(url).sourceTasks.add(stateEntry.taskLabel);
    }
  }

  return [...entriesByUrl.values()].map((entry) => ({
    detail: entry.detail,
    sourceTasksText: [...entry.sourceTasks].sort().join(" | ")
  }));
}

async function writeCombinedWorkbook(stateEntries, options = {}) {
  const fileLabel = options.fileLabel
    ? `_${sanitizeFileStem(options.fileLabel, "file")}`
    : "";
  const outputPath = path.join(
    OUTPUT_DIR,
    `all_queries${fileLabel}_${timestampForFile()}.xlsx`
  );
  const entries = buildCombinedWorkbookEntries(stateEntries);
  return writeWorkbookEntries(entries, outputPath, {
    ...options,
    includeSourceTasks: true
  });
}

async function loadTrackedStateEntries() {
  const files = await fsp.readdir(STATE_DIR, { withFileTypes: true }).catch(() => []);
  const entries = [];

  for (const entry of files) {
    if (
      !entry.isFile() ||
      path.extname(entry.name).toLowerCase() !== ".json" ||
      entry.name === path.basename(SITEMAP_CACHE_PATH)
    ) {
      continue;
    }

    const statePath = path.join(STATE_DIR, entry.name);
    const rawState = await loadJsonIfExists(statePath);
    if (!rawState || !rawState.mode || !rawState.query) {
      continue;
    }

    const state = hydrateState(rawState, rawState.mode, rawState.query);
    if (Object.keys(state.productsByUrl).length === 0) {
      continue;
    }

    const task = {
      mode: state.mode,
      query: state.query
    };

    entries.push({
      statePath,
      state,
      task,
      taskLabel: buildTaskLabel(task.mode, task.query)
    });
  }

  return entries.sort((a, b) => a.taskLabel.localeCompare(b.taskLabel));
}

function applyPriceRefreshResult(detail, result) {
  detail.price = result.price;
  detail.currency = result.currency;
  detail.availability = result.availability;
  detail.scrapedAt = result.scrapedAt;
}

async function runPriceUpdate() {
  const stateEntries = await loadTrackedStateEntries();
  if (stateEntries.length === 0) {
    console.log("No saved product states were found for price update.");
    return null;
  }

  const urlMap = new Map();
  for (const stateEntry of stateEntries) {
    for (const url of Object.keys(stateEntry.state.productsByUrl)) {
      if (!urlMap.has(url)) {
        urlMap.set(url, []);
      }
      urlMap.get(url).push(stateEntry.taskLabel);
    }
  }

  const uniqueUrls = [...urlMap.keys()].sort((a, b) => a.localeCompare(b));
  const refreshResults = new Map();

  for (const url of uniqueUrls) {
    console.log(`Refreshing price: ${url}`);
    try {
      const result = await scrapeProductLiveFields(url);
      const status = result.hasPrice ? "success" : "no_price";
      refreshResults.set(url, {
        ...result,
        status
      });

      if (status === "no_price") {
        console.log("  No price found on page. Price will be left blank.");
      }
    } catch (error) {
      refreshResults.set(url, {
        status: "failed",
        error: error.message
      });
      console.error(`  Failed: ${error.message}`);
    }
  }

  const batchTimestamp = new Date().toISOString();
  const perStateResults = [];
  let successCount = 0;
  let noPriceCount = 0;
  let failedCount = 0;

  for (const result of refreshResults.values()) {
    if (result.status === "success") {
      successCount += 1;
    } else if (result.status === "no_price") {
      noPriceCount += 1;
    } else {
      failedCount += 1;
    }
  }

  for (const stateEntry of stateEntries) {
    const productUrls = Object.keys(stateEntry.state.productsByUrl);
    const summary = {
      totalProducts: productUrls.length,
      refreshedCount: 0,
      noPriceCount: 0,
      failedCount: 0,
      failedUrls: [],
      noPriceUrls: []
    };

    for (const [url, detail] of Object.entries(stateEntry.state.productsByUrl)) {
      const result = refreshResults.get(url);
      if (!result) {
        continue;
      }

      if (result.status === "success") {
        applyPriceRefreshResult(detail, result);
        summary.refreshedCount += 1;
        continue;
      }

      if (result.status === "no_price") {
        applyPriceRefreshResult(detail, {
          ...result,
          price: null
        });
        summary.noPriceCount += 1;
        summary.noPriceUrls.push(url);
        continue;
      }

      summary.failedCount += 1;
      summary.failedUrls.push(url);
    }

    const outputPath = await writeWorkbook(stateEntry.task, stateEntry.state, {
      fileLabel: "price_update"
    });

    summary.outputPath = outputPath;
    stateEntry.state.meta.lastOutputPath = outputPath;
    stateEntry.state.meta.lastPriceUpdateAt = batchTimestamp;
    stateEntry.state.meta.lastPriceUpdateOutputPath = outputPath;
    stateEntry.state.meta.lastPriceUpdateSummary = summary;
    await saveState(stateEntry.statePath, stateEntry.state);

    perStateResults.push({
      taskLabel: stateEntry.taskLabel,
      outputPath,
      summary
    });
  }

  const combinedOutputPath = await writeCombinedWorkbook(stateEntries, {
    fileLabel: "price_update"
  });

  console.log("");
  console.log("Finished price update.");
  console.log(`State files scanned: ${stateEntries.length}`);
  console.log(`Unique products refreshed: ${uniqueUrls.length}`);
  console.log(`Success: ${successCount}`);
  console.log(`No price: ${noPriceCount}`);
  console.log(`Failed: ${failedCount}`);
  console.log(`Per-query workbooks: ${perStateResults.length}`);
  console.log(`Combined workbook: ${combinedOutputPath}`);
  console.log("");

  for (const result of perStateResults) {
    console.log(
      `${result.taskLabel} -> updated ${result.summary.refreshedCount}, no price ${result.summary.noPriceCount}, failed ${result.summary.failedCount}`
    );
    console.log(`Workbook: ${result.outputPath}`);
  }

  if (perStateResults.length > 0) {
    console.log("");
  }

  return {
    stateCount: stateEntries.length,
    uniqueProductCount: uniqueUrls.length,
    successCount,
    noPriceCount,
    failedCount,
    combinedOutputPath,
    perStateResults
  };
}

function printHelp() {
  console.log("");
  console.log("Commands:");
  console.log("  brand <name>   Scrape a brand page limited to phones, tablets, laptops/computers");
  console.log("  model <name>   Scrape products that match a phone/tablet/laptop model query");
  console.log("  update price   Refresh latest price/currency/availability for all saved products");
  console.log("  help           Show this help");
  console.log("  exit | quit    Exit the CLI");
  console.log("");
  console.log("Examples:");
  console.log("  brand samsung");
  console.log("  model galaxy a57");
  console.log("  update price");
  console.log("  samsung");
  console.log("  galaxy s26");
  console.log("");
}

async function runTask(task, sitemap) {
  const { filePath: statePath, state } = await loadState(task.mode, task.query);
  await migrateStateForVariantParents(state, statePath, sitemap);
  await normalizeExistingProductDirectories(state, statePath);
  state.meta.lastStartedAt = new Date().toISOString();
  await saveState(statePath, state);

  if (task.mode === "brand") {
    await discoverBrandProducts(task, sitemap, state, statePath);
  } else {
    await discoverModelProducts(task, sitemap, state, statePath);
  }

  if (state.pendingProducts.length === 0 && Object.keys(state.productsByUrl).length === 0) {
    console.log("No matching product URLs were discovered.");
    return null;
  }

  await processProducts(task, state, statePath, sitemap);

  if (Object.keys(state.productsByUrl).length === 0) {
    console.log("No valid products were collected for this query.");
    if (state.pendingProducts.length > 0) {
      console.log(`Pending products kept for resume: ${state.pendingProducts.length}`);
    }
    return null;
  }

  const outputPath = await writeWorkbook(task, state);
  state.meta.lastOutputPath = outputPath;
  state.meta.lastFinishedAt = new Date().toISOString();
  await saveState(statePath, state);

  console.log("");
  console.log(`Finished query: ${task.mode} ${task.query}`);
  console.log(`Collected products: ${Object.keys(state.productsByUrl).length}`);
  console.log(`Pending for resume: ${state.pendingProducts.length}`);
  console.log(`Skipped: ${Object.keys(state.skippedProducts).length}`);
  console.log(`Workbook: ${outputPath}`);
  console.log("");

  return outputPath;
}

async function main() {
  await ensureDirectories();
  const sitemap = await loadSitemapData();
  await upgradeSavedStates(sitemap);
  const rl = readline.createInterface({
    input: stdin,
    output: stdout
  });

  printHelp();

  try {
    while (true) {
      let answer = "";
      try {
        answer = await rl.question("mobileciti> ");
      } catch (error) {
        if (error && error.code === "ERR_USE_AFTER_CLOSE") {
          break;
        }
        throw error;
      }
      const input = normalizeText(answer);
      if (!input) {
        if (!stdin.isTTY) {
          break;
        }
        continue;
      }

      if (/^(exit|quit)$/i.test(input)) {
        break;
      }

      if (/^help$/i.test(input)) {
        printHelp();
        continue;
      }

      if (/^update\s+price$/i.test(input)) {
        try {
          await runPriceUpdate();
        } catch (error) {
          console.error(`Price update failed: ${error.message}`);
        }
        continue;
      }

      const task = resolveQueryMode(input, sitemap);
      console.log(`Mode: ${task.mode}`);
      console.log(`Query: ${task.query}`);

      try {
        await runTask(task, sitemap);
      } catch (error) {
        console.error(`Task failed: ${error.message}`);
      }
    }
  } finally {
    rl.close();
  }
}

main().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
