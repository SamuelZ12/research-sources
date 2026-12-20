  function readRate(response) {
    function integer(name) {
      const value = response.headers.get("x-rate-limit-" + name);
      return /^\d+$/.test(value) && Number.isSafeInteger(Number(value)) ? Number(value) : null;
    }
    return {remaining: integer("remaining"), reset: integer("reset")};
  }
