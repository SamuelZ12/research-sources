async ({handle,limit,maxRequests,reserve,application,ops,resume}) => {
  /* PROJECT_TWEET */
  /* RATE */
  let rate;
  let requests = 1;
  if (performance.getEntriesByType("navigation")[0]?.responseStatus === 429) return {error:"rate_limited",requests};
  if (location.origin === "https://x.com" && document.contentType === "text/html" &&
      document.querySelector('iframe[src*="challenges.cloudflare.com"], input[name="cf-turnstile-response"]'))
    return {error: "blocked", challenge: true, requests};
  if (location.href !== "https://x.com/robots.txt" || document.contentType !== "text/plain" ||
      performance.getEntriesByType("navigation")[0]?.responseStatus !== 200) return {error:"blocked",requests};
  const csrf = await cookieStore.get("ct0");
  if (!csrf) return {error:"auth_failed",requests};
  async function read(name,variables) {
    const op = ops[name];
    const query = new URLSearchParams({variables:JSON.stringify(variables), features:JSON.stringify(op.features),
      fieldToggles:JSON.stringify(op.toggles)});
    requests++;
    const drop = error => { throw Error(lost(error)); };
    const resp = await fetch("/i/api/graphql/"+op.id+"/"+name+"?"+query, {credentials:"same-origin",redirect:"manual",
      cache:"no-store",signal:AbortSignal.timeout(10000), headers:{authorization:"Bearer "+application,
        "x-csrf-token":csrf.value,"x-twitter-auth-type":"OAuth2Session","x-twitter-active-user":"yes"}}).catch(drop);
    if (resp.type === "opaqueredirect") throw Error("blocked");
    const current = readRate(resp);
    if (resp.status === 429) throw Object.assign(Error("rate_limited"), {rate: current});
    if (resp.headers.get("content-type")?.includes("html")) throw Error("blocked");
    if ([401,403].includes(resp.status)) throw Error("auth_failed");
    if (!resp.ok) throw Error("upstream_error");
    const doc = await resp.json().catch(drop);
    if (doc.errors?.length) {
      const codes = doc.errors.map(e => Number(e.code));
      if (codes.includes(88)) throw Object.assign(Error("rate_limited"), {rate: current});
      if (codes.some(code => [32, 89, 215].includes(code))) throw Error("auth_failed");
      throw Error("blocked");
    }
    if (name === "UserByScreenName" && doc.data && typeof doc.data === "object" && !Array.isArray(doc.data)
        && !Object.keys(doc.data).length) throw Error("no_account");
    if (!doc.data?.user?.result) throw Error("upstream_error");
    if (!rate || rate.remaining === null || (current.remaining !== null && current.remaining < rate.remaining))
      rate = current;
    return doc.data.user.result;
  }
  async function lookup() {
    const u = await read("UserByScreenName",{screen_name:handle,withSafetyModeUserFields:true});
    if (u.__typename === "UserUnavailable" && u.reason === "Suspended") throw Error("suspended");
    const screen_name = u.core?.screen_name || u.legacy?.screen_name;
    if (!u.rest_id || screen_name?.toLowerCase() !== handle.toLowerCase()) throw Error("upstream_error");
    const legacy = u.legacy || {};
    const account = {rest_id: u.rest_id, core: {screen_name, name: u.core?.name, created_at: u.core?.created_at},
      privacy: {protected: u.privacy?.protected}, location: {location: u.location?.location},
      avatar: {image_url: u.avatar?.image_url}, legacy: {}};
    for (const key of ["name", "description", "url", "location", "created_at", "followers_count",
      "friends_count", "statuses_count", "favourites_count", "media_count", "protected",
      "profile_image_url_https", "profile_banner_url"]) account.legacy[key] = legacy[key];
    account.legacy.entities = {};
    for (const key of ["description", "url"]) {
      const links = legacy.entities?.[key]?.urls || [];
      account.legacy.entities[key] = {urls: links.map(({url, expanded_url, display_url}) =>
        ({url, expanded_url, display_url}))};
    }
    return account;
  }
  let account = resume?.account;
  const tweets = new Map((resume?.tweets || []).map(entry => [entry.tweet.rest_id, entry]));
  try {
    account ||= await lookup();
    const screen_name = account.core.screen_name;
    let cursor = resume?.cursor;
    while (true) {
      if (rate && rate.remaining !== null && rate.remaining <= reserve)
        return {account, rate, tweets: [...tweets.values()], cursor, requests, truncated: "rate_limited"};
      if (requests >= maxRequests) break;
      const vars = {userId:account.rest_id,count:Math.min(100,limit-tweets.size),includePromotedContent:false,
        withQuickPromoteEligibilityTweetFields:true,withVoice:true};
      if (cursor) vars.cursor = cursor;
      const result = await read("UserTweets",vars);
      const timeline = (result.timeline_v2 || result.timeline)?.timeline;
      if (!Array.isArray(timeline?.instructions)) throw Error("upstream_error");
      let next, recognized = false;
      let listed = 0;
      for (const instruction of timeline.instructions) {
        if (instruction.type !== "TimelineAddEntries") continue;
        if (!Array.isArray(instruction.entries)) throw Error("upstream_error");
        recognized = true;
        for (const entry of instruction.entries) {
          const content = entry.content;
          if (content?.cursorType === "Bottom") {next=content.value; continue;}
          if (content?.cursorType) continue;
          const items = content?.items?.map(i => i.item?.itemContent) || [content?.itemContent];
          for (const item of items) {
            if (item?.itemType === "TimelineUser") continue;
            if (item?.promotedMetadata) continue;
            let tweet = item?.tweet_results?.result;
            if (tweet?.__typename === "TweetWithVisibilityResults") tweet = tweet.tweet;
            const repost = tweet?.legacy?.retweeted_status_result?.result;
            const wrapperAuthor = tweet?.core?.user_results?.result;
            const author = wrapperAuthor?.core?.screen_name || wrapperAuthor?.legacy?.screen_name;
            if (author?.toLowerCase() !== handle.toLowerCase()) throw Error("upstream_error");
            listed++;
            const record = project(repost || tweet);
            if (!record) throw Error("upstream_error");
            tweets.set(record.rest_id,{tweet:record,reposted_by:repost?screen_name:null});
            if (tweets.size === limit) return {account, rate, tweets: [...tweets.values()], requests};
          }
        }
      }
      // X ends a timeline with a page of cursors only, its bottom cursor repeating the last one (seen 2026-12-09).
      const end = !next || (next === cursor && !listed);
      if (!recognized || (!tweets.size && end && account.legacy.statuses_count !== 0)) throw Error("upstream_error");
      if (tweets.size >= limit || end) return {account, rate, tweets:[...tweets.values()],requests};
      if (next === cursor) throw Error("upstream_error");
      cursor = next;
    }
    if (tweets.size) return {account, rate, tweets: [...tweets.values()], requests, capped: true};
    return {error: "upstream_error", requests};
  } catch (error) {
    if (["no_account", "suspended"].includes(error.message)) return {error: "not_found", reason: error.message, requests};
    const read = account ? {account, tweets: [...tweets.values()]} : {};
    if (error.message === "rate_limited") return {...read, error: "rate_limited", rate: error.rate, requests};
    return {...read, error: ["auth_failed", "blocked", "timeout", "network_error"].includes(error.message)
      ? error.message : "upstream_error", requests};
  }
}
