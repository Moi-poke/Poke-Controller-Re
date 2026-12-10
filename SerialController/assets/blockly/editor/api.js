// Blockly エディタ共通の HTTP API ヘルパ（r.ok 検証・JSON 解析の一本化）。
var PokeconApi = (function () {
  "use strict";

  function parseJsonResponse(res) {
    return res
      .json()
      .catch(function () {
        return {
          ok: false,
          message: "応答を読み取れません (HTTP " + (res.status || 0) + ")",
        };
      })
      .then(function (data) {
        if (
          res.ok === false &&
          data &&
          typeof data === "object" &&
          data.ok !== false
        ) {
          data.ok = false;
          if (!data.message) {
            data.message =
              "通信に失敗しました (HTTP " + (res.status || 0) + ")";
          }
        }
        return data;
      });
  }

  function getJson(url) {
    return fetch(url).then(parseJsonResponse);
  }

  function postJson(url, payload) {
    return fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload == null ? {} : payload),
    }).then(parseJsonResponse);
  }

  return {
    getJson: getJson,
    postJson: postJson,
    parseJsonResponse: parseJsonResponse,
  };
})();
