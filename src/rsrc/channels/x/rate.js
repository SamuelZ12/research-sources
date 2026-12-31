  function readRate(response) {
    function integer(name) {
      const value = response.headers.get("x-rate-limit-" + name);
      return /^\d+$/.test(value) && Number.isSafeInteger(Number(value)) ? Number(value) : null;
    }
    return {remaining: integer("remaining"), reset: integer("reset")};
  }
  // A request or a body that did not arrive. fetch hides why, so redirects are asked for as answers
  // (redirect: "manual") and checked apart from this.
  function lost(error) {
    return error.name === "TimeoutError" ? "timeout" : error.name === "SyntaxError" ? "upstream_error" : "network_error";
  }
