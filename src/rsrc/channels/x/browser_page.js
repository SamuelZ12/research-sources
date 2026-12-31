async ({path, variables, application, features, id}) => {
  const nav = performance.getEntriesByType("navigation")[0];
  if (nav?.responseStatus === 429) return {error: "rate_limited", dispatched: false};
  if (location.origin === "https://x.com" && document.contentType === "text/html" &&
      document.querySelector('iframe[src*="challenges.cloudflare.com"], input[name="cf-turnstile-response"]'))
    return {error: "blocked", challenge: true, dispatched: false};
  if (location.href !== "https://x.com/robots.txt" || document.contentType !== "text/plain"
      || nav?.responseStatus !== 200) return {error: "blocked", dispatched: false};
  const csrf = await cookieStore.get("ct0");
  if (!csrf) return {error: "auth_failed", dispatched: false};
  let response;
  try {
    response = await fetch(path + "?" + new URLSearchParams({variables: JSON.stringify(variables)}), {
      method: "POST", credentials: "same-origin", redirect: "manual", cache: "no-store",
      headers: {authorization: "Bearer " + application, "x-csrf-token": csrf.value,
        "content-type": "application/json", "x-twitter-active-user": "yes",
        "x-twitter-auth-type": "OAuth2Session", "x-twitter-client-language": "en"},
      body: JSON.stringify({features, queryId: id}), signal: AbortSignal.timeout(10000)
    });
  } catch (error) {
    return {error: lost(error)};
  }
  if (response.type === "opaqueredirect") return {error: "blocked"};
  /* RATE */
  const rate = readRate(response);
  if (response.status === 429) return {error: "rate_limited", rate};
  if (response.headers.get("content-type")?.includes("html")) return {error: "blocked"};
  if ([401, 403].includes(response.status)) return {error: "auth_failed"};
  if (response.status === 404) return {error: "query_id_rejected", status: 404};
  if (!response.headers.get("content-type")?.includes("json"))
    return {error: "upstream_error"};
  let doc;
  try {
    doc = await response.json();
  } catch (error) {
    return {error: lost(error)};
  }
  if (doc.errors?.length) {
    const codes = doc.errors.map(e => Number(e.code));
    if (codes.includes(88)) return {error: "rate_limited", rate};
    if (codes.some(c => [32,89,215].includes(c))) return {error: "auth_failed"};
    if ([200,400,422].includes(response.status) && doc.errors.every(e =>
      e.extensions?.code === "GRAPHQL_VALIDATION_FAILED" ||
      (e.path?.includes("rawQuery") && /must be defined/i.test(e.message))))
      return {error: "query_id_rejected", status: response.status};
    return {error: "blocked"};
  }
  if (!response.ok) return {error: "upstream_error"};
  const instructions = doc.data?.search_by_raw_query?.search_timeline?.timeline?.instructions;
  if (!Array.isArray(instructions) || !instructions.length) return {error: "upstream_error"};

  /* PROJECT_TWEET */
  const tweets = [];
  let cursor = null, recognized = false, unreadable = false, ended = false;
  for (const instruction of instructions) {
    if (instruction.type === "TimelineAddEntries" && instruction.entries?.length === 0) recognized = true;
    if (instruction.type === "TimelineTerminateTimeline" && instruction.direction === "Bottom") recognized = ended = true;
    const added = instruction.type === "TimelineAddToModule" && instruction.moduleItems?.length
      ? [{content: {items: instruction.moduleItems}}] : [];
    for (const entry of [...(instruction.entries || []), ...(instruction.entry ? [instruction.entry] : []), ...added]) {
      const c = entry.content;
      if (["Bottom", "Top"].includes(c?.cursorType)) {
        recognized = true;
        if (c.cursorType === "Bottom") cursor = c.value;
        continue;
      }
      for (const item of [c?.itemContent, ...(c?.items || []).map(i => i.item?.itemContent)].filter(Boolean)) {
        const tweet = project(item.tweet_results?.result);
        if (tweet) tweets.push(tweet);
        else unreadable = true;
      }
      if (!c?.itemContent && !c?.items?.length) unreadable = true;
    }
  }
  return tweets.length || (recognized && !unreadable) ? {tweets, cursor: ended ? null : cursor, rate} : {error: "upstream_error"};
}
