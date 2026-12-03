// Importing this module from a client component is a build-time contradiction: `window` only
// exists in the browser, so the bundle that reaches a user can never carry what depends on it.
// Modules holding secrets, upstream URLs or identity headers import it first.
if (typeof window !== "undefined") {
  throw new Error("server_only_module_imported_in_browser");
}

export {};
