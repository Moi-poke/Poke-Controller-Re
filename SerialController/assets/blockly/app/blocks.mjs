// blocks.mjs - Python SSOT カタログから Blockly v13 ブロック・ツールボックスを動的構築
// P0修正: (1) %1..%N プレースホルダの正確な位置展開 (2) 未登録値を無言消去しない FieldDynamicDropdown
// P1修正: advanced:true フィールドを非表示スロットで保持し、選択時に右パネルで編集可能にする

import { registerStickPadField } from "./stick_pad.mjs";
import { registerTemplatePickerField } from "./template_picker.mjs";

const Blockly = globalThis.Blockly;
const ICON_BASE = "./icons/";

let _currentAssets = { scenes: [], regions: [], templates: [], watch: [], commands: [] };
let _currentInputs = [];
let _specMap = new Map();

export function setDynamicSources(assets, inputs) {
  if (assets) _currentAssets = assets;
  if (Array.isArray(inputs)) _currentInputs = inputs;
}

export function getBlockSpec(type) {
  return _specMap.get(type) || null;
}

function makeIconField(iconName) {
  if (!iconName) return null;
  return {
    type: "field_image",
    src: `${ICON_BASE}${iconName}.png`,
    width: 18,
    height: 18,
    alt: "",
  };
}

function resolveDynamicOptions(sourceKind, staticOptions) {
  if (sourceKind === "scene_picker") {
    const items = (_currentAssets.scenes || []).map((s) => [s.label || s.value, s.value]);
    return items.length ? items : [["（シーン未登録）", ""]];
  }
  if (sourceKind === "region_picker") {
    const items = (_currentAssets.regions || []).map((r) => [r.label || r.value, r.value]);
    return items.length ? items : [["（領域未登録）", ""]];
  }
  if (sourceKind === "template_picker") {
    const items = (_currentAssets.templates || []).map((t) => [t.label || t.value, t.value]);
    return items.length ? items : [["（画像未登録）", ""]];
  }
  if (sourceKind === "command_picker") {
    const items = (_currentAssets.commands || []).map((c) => [c.label || c.value, c.value]);
    return items.length ? items : [["（コマンドなし）", ""]];
  }
  if (sourceKind === "watch_picker") {
    const items = (_currentAssets.watch || []).map((w) => [w.label || w.value, w.value]);
    return items.length ? items : [["（ルールなし）", ""]];
  }
  if (sourceKind === "input_key_picker") {
    const items = (_currentInputs || []).map((inp) => [inp.title || inp.key, inp.key]);
    return items.length ? items : [["（設定を追加してください）", ""]];
  }
  const opts = Array.isArray(staticOptions) ? staticOptions : [];
  return opts.length ? opts.map((o) => [o.label || o.value, o.value]) : [["—", ""]];
}

function registerCropPickerField(Blockly, onOpenCropModal) {
  _onOpenCropModal = typeof onOpenCropModal === "function" ? onOpenCropModal : null;
  if (
    Blockly.fieldRegistry.getClass &&
    Blockly.fieldRegistry.getClass("field_crop_picker")
  ) {
    return;
  }

  class FieldCropPicker extends Blockly.Field {
    constructor(value) {
      super(value == null ? "" : String(value));
      this.SERIALIZABLE = true;
      this.CURSOR = "pointer";
    }

    static fromJson(options) {
      return new FieldCropPicker(options?.value);
    }

    doClassValidation_(newValue) {
      return newValue == null ? "" : String(newValue).trim();
    }

    getText_() {
      const val = String(this.getValue() || "").trim();
      return val ? `${val} ▾` : "全画面 ▾";
    }

    showEditor_() {
      if (this.getSourceBlock?.()?.isInFlyout) return;
      if (_onOpenCropModal) {
        _onOpenCropModal(this);
      }
    }
  }

  Blockly.fieldRegistry.register("field_crop_picker", FieldCropPicker);
}

/** OpenCV HSV 範囲（H:0..179, S/V:0..255）の中央値から CSS RGB 色を返す。 */
export function hsvRangeToCss(h1, s1, v1, h2, s2, v2) {
  const num = (v, fb) => {
    const n = Number(v);
    return Number.isFinite(n) ? n : fb;
  };
  const hLo = num(h1, 0);
  const hHi = num(h2, 179);
  const hMid = hLo <= hHi ? (hLo + hHi) / 2 : ((hLo + hHi + 180) / 2) % 180;
  const sMid = Math.max(0, Math.min(255, (num(s1, 0) + num(s2, 255)) / 2)) / 255;
  const vMid = Math.max(0, Math.min(255, (num(v1, 0) + num(v2, 255)) / 2)) / 255;
  const hDeg = ((hMid * 2) % 360 + 360) % 360;
  const c = vMid * sMid;
  const x = c * (1 - Math.abs(((hDeg / 60) % 2) - 1));
  const m = vMid - c;
  let r = 0;
  let g = 0;
  let b = 0;
  if (hDeg < 60) [r, g, b] = [c, x, 0];
  else if (hDeg < 120) [r, g, b] = [x, c, 0];
  else if (hDeg < 180) [r, g, b] = [0, c, x];
  else if (hDeg < 240) [r, g, b] = [0, x, c];
  else if (hDeg < 300) [r, g, b] = [x, 0, c];
  else [r, g, b] = [c, 0, x];
  const toByte = (u) => Math.max(0, Math.min(255, Math.round((u + m) * 255)));
  return `rgb(${toByte(r)}, ${toByte(g)}, ${toByte(b)})`;
}

let _HsvSwatchClass = null;

function registerHsvSwatchField(Blockly) {
  if (_HsvSwatchClass) {
    return _HsvSwatchClass;
  }
  const SVG_NS = "http://www.w3.org/2000/svg";

  class FieldHsvSwatch extends Blockly.Field {
    constructor(color = "#808080") {
      super(color);
      this.SERIALIZABLE = false;
      this.size_ = new Blockly.utils.Size(18, 18);
    }

    initView() {
      this.fieldGroup_.innerHTML = "";
      this.rectEl_ = document.createElementNS(SVG_NS, "rect");
      this.rectEl_.setAttribute("class", "hsv-swatch-chip");
      this.rectEl_.setAttribute("x", "1");
      this.rectEl_.setAttribute("y", "1");
      this.rectEl_.setAttribute("width", "16");
      this.rectEl_.setAttribute("height", "16");
      this.rectEl_.setAttribute("rx", "4");
      this.rectEl_.setAttribute("stroke", "#FFFFFF");
      this.rectEl_.setAttribute("stroke-width", "1.5");
      this.rectEl_.style.setProperty("stroke", "#FFFFFF", "important");
      this.fieldGroup_.appendChild(this.rectEl_);
      this.render_();
    }

    render_() {
      const css = String(this.getValue() || "#808080");
      if (this.rectEl_) {
        this.rectEl_.setAttribute("fill", css);
        this.rectEl_.style.setProperty("fill", css, "important");
      }
      this.size_ = new Blockly.utils.Size(18, 18);
    }
  }

  _HsvSwatchClass = FieldHsvSwatch;
  if (!Blockly.registry?.hasItem?.(Blockly.registry.Type.FIELD, "field_hsv_swatch")) {
    Blockly.fieldRegistry.register("field_hsv_swatch", FieldHsvSwatch);
  }
  return _HsvSwatchClass;
}

let _onOpenCropModal = null;

function registerDynamicDropdownField() {
  if (Blockly.fieldRegistry.getClass && Blockly.fieldRegistry.getClass("field_dynamic_dropdown")) {
    return;
  }

  class FieldDynamicDropdown extends Blockly.FieldDropdown {
    constructor(sourceKind, staticOptions, initialValue) {
      const staticList = Array.isArray(staticOptions) ? staticOptions : [];
      super(function () {
        const list = resolveDynamicOptions(sourceKind, staticList);
        const cur = this && typeof this.getValue === "function" ? this.getValue() : "";
        if (cur && !list.some((pair) => pair[1] === cur)) {
          return [[`⚠ ${cur}（未登録）`, cur], ...list];
        }
        return list;
      });
      this.sourceKind_ = sourceKind;
      this.staticOptions_ = staticList;
      if (initialValue != null && initialValue !== "") {
        this.value_ = String(initialValue);
        this.selectedOption_ = [`${initialValue}`, String(initialValue)];
      }
    }

    static fromJson(options) {
      return new FieldDynamicDropdown(
        options?.sourceKind || "static",
        options?.staticOptions || [],
        options?.value
      );
    }

    doClassValidation_(newValue) {
      if (newValue === null || newValue === undefined) return this.getValue();
      const str = String(newValue);
      const list = resolveDynamicOptions(this.sourceKind_, this.staticOptions_);
      if (list.some((pair) => pair[1] === str)) {
        return str;
      }
      // 未知値・別 Pack の資産名でも無言で "" に消さずそのまま保持する
      if (str !== "") {
        return str;
      }
      return list.length ? list[0][1] : "";
    }

    getText_() {
      const val = this.getValue();
      const list = resolveDynamicOptions(this.sourceKind_, this.staticOptions_);
      const hit = list.find((pair) => pair[1] === val);
      if (hit) return hit[0];
      if (val) return `⚠ ${val}（未登録）`;
      return list.length ? list[0][0] : "";
    }
  }

  Blockly.fieldRegistry.register("field_dynamic_dropdown", FieldDynamicDropdown);
}

function buildFieldDef(fieldSpec, blockType) {
  const name = fieldSpec.name;
  const ftype = fieldSpec.type;
  if (ftype === "stick_pad") {
    return {
      type: "field_stick_pad",
      name,
      value: fieldSpec.default == null ? "90,100" : String(fieldSpec.default),
    };
  }
  if (ftype === "number") {
    const obj = {
      type: "field_number",
      name,
      value: fieldSpec.default == null ? 0 : Number(fieldSpec.default),
    };
    if (fieldSpec.min != null) obj.min = Number(fieldSpec.min);
    if (fieldSpec.max != null) obj.max = Number(fieldSpec.max);
    return obj;
  }
  if (ftype === "checkbox") {
    return {
      type: "field_checkbox",
      name,
      checked: Boolean(fieldSpec.default),
    };
  }
  if (ftype === "template_picker") {
    return {
      type: "field_template_picker",
      name,
      value: fieldSpec.default == null ? "" : String(fieldSpec.default),
    };
  }
  if (ftype === "crop_picker") {
    return {
      type: "field_crop_picker",
      name,
      value: fieldSpec.default == null ? "" : String(fieldSpec.default),
    };
  }
  if (
    ftype === "scene_picker" ||
    ftype === "region_picker" ||
    ftype === "command_picker"
  ) {
    return {
      type: "field_dynamic_dropdown",
      name,
      sourceKind: ftype,
      value: fieldSpec.default == null ? "" : String(fieldSpec.default),
    };
  }
  if (name === "RULE" && ftype === "dropdown") {
    return {
      type: "field_dynamic_dropdown",
      name,
      sourceKind: "watch_picker",
      value: fieldSpec.default == null ? "" : String(fieldSpec.default),
    };
  }
  if (blockType === "pokecon_input_get" && name === "KEY") {
    return {
      type: "field_dynamic_dropdown",
      name,
      sourceKind: "input_key_picker",
      value: fieldSpec.default == null ? "" : String(fieldSpec.default),
    };
  }
  if (ftype === "dropdown" || ftype === "button") {
    const opts = (fieldSpec.options || []).map((o) => [o.label || o.value, o.value]);
    return {
      type: "field_dropdown",
      name,
      options: opts.length ? opts : [["—", ""]],
    };
  }
  if (ftype === "variable") {
    return {
      type: "field_variable",
      name,
      variable: fieldSpec.default ? String(fieldSpec.default) : "x",
    };
  }
  return {
    type: "field_input",
    name,
    text: fieldSpec.default == null ? "" : String(fieldSpec.default),
  };
}

function defineSingleBlock(spec) {
  const type = spec.type;
  _specMap.set(type, spec);
  if (spec.standard) return;

  const args0 = [];
  const parts0 = [];
  let idx = 0;

  const ico = makeIconField(spec.icon);
  const rawLabel = String(spec.message || spec.label || type);
  const fields = spec.fields || [];
  const inputsDef = spec.inputs || [];
  const visibleFields = fields.filter((f) => !f.advanced);
  const advancedFields = fields.filter((f) => f.advanced);
  const lines = rawLabel.split("\n");
  const isMultiLine = lines.length > 1;

  const def = {
    type,
    colour: spec.colour || "#4338CA",
    tooltip: spec.tooltip || "",
    inputsInline: spec.kind !== "hat" && !isMultiLine,
  };

  let msgIdx = 0;
  if (/%[1-9]/.test(rawLabel)) {
    // %k を visibleFields[k - 1] の実フィールド定義にその場で置換する（\n 区切りで複数行対応）
    const used = new Set();
    lines.forEach((lineText, lineNo) => {
      const lParts = [];
      const lArgs = [];
      let lIdx = 0;
      if (lineNo === 0 && ico) {
        lIdx += 1;
        lParts.push(`%${lIdx}`);
        lArgs.push(ico);
      }
      const tokens = lineText.split(/(%[1-9])/g);
      for (const tok of tokens) {
        if (!tok) continue;
        const m = tok.match(/^%([1-9])$/);
        if (m) {
          const fi = Number.parseInt(m[1], 10) - 1;
          const fspec = visibleFields[fi];
          if (fspec) {
            used.add(fi);
            lIdx += 1;
            lParts.push(`%${lIdx}`);
            lArgs.push(buildFieldDef(fspec, type));
          }
        } else {
          const trimmed = tok.trim();
          if (trimmed) lParts.push(trimmed);
        }
      }
      if (lineNo === lines.length - 1) {
        visibleFields.forEach((fspec, fi) => {
          if (used.has(fi)) return;
          lIdx += 1;
          lParts.push(`${fspec.label || fspec.name} %${lIdx}`);
          lArgs.push(buildFieldDef(fspec, type));
        });
      }
      def[`message${msgIdx}`] = lParts.join(" ");
      if (lArgs.length) def[`args${msgIdx}`] = lArgs;
      msgIdx += 1;
    });
    if (def.message0 !== undefined) {
      parts0.splice(0, parts0.length, def.message0);
    }
  } else {
    if (ico) {
      idx += 1;
      parts0.push(`%${idx}`);
      args0.push(ico);
    }
    parts0.push(rawLabel);
    if (type === "pokecon_input_get") {
      idx += 1;
      parts0.push(`%${idx}`);
      args0.push({
        type: "field_dynamic_dropdown",
        name: "KEY",
        sourceKind: "input_key_picker",
        value: "",
      });
    } else {
      for (const fspec of visibleFields) {
        idx += 1;
        parts0.push(`${fspec.label || fspec.name} %${idx}`);
        args0.push(buildFieldDef(fspec, type));
      }
    }
    def.message0 = parts0.join(" ");
    def.args0 = args0.length ? args0 : undefined;
    msgIdx = 1;
  }

  if (spec.kind === "hat") {
    // ハットブロック（pokecon_program / pokecon_sub_def）の statement/value 入力は
    // 別行 messageN に置き、横並びの巨大な板ではなく C 字口で子ブロックを包む
    for (const inp of inputsDef) {
      def[`message${msgIdx}`] = `${inp.label || ""} %1`.trim();
      def[`args${msgIdx}`] = [
        {
          type: inp.kind === "statement" ? "input_statement" : "input_value",
          name: inp.name,
          ...(inp.check ? { check: inp.check } : {}),
        },
      ];
      msgIdx += 1;
    }
  } else if (inputsDef.length > 0) {
    const lastIdx = Math.max(0, msgIdx - 1);
    const baseParts = def[`message${lastIdx}`] ? [def[`message${lastIdx}`]] : [];
    const baseArgs = Array.isArray(def[`args${lastIdx}`]) ? [...def[`args${lastIdx}`]] : [];
    let lIdx = baseArgs.length;
    for (const inp of inputsDef) {
      lIdx += 1;
      baseParts.push(`${inp.label || ""} %${lIdx}`);
      baseArgs.push({
        type: inp.kind === "statement" ? "input_statement" : "input_value",
        name: inp.name,
        ...(inp.check ? { check: inp.check } : {}),
      });
    }
    def[`message${lastIdx}`] = baseParts.join(" ");
    def[`args${lastIdx}`] = baseArgs.length ? baseArgs : undefined;
  }

  // advanced フィールドは非表示ダミー入力に置き、JSON 保存・Undo・AI パッチとの互換性を維持する
  if (advancedFields.length > 0) {
    const advArgs = advancedFields.map((fspec) => buildFieldDef(fspec, type));
    const advMsg = advArgs.map((_, i) => `%${i + 1}`).join(" ");
    def[`message${msgIdx}`] = advMsg;
    def[`args${msgIdx}`] = advArgs;
  }

  if (spec.kind === "hat") {
    def.inputsInline = false;
  } else if (spec.kind === "value") {
    def.output = spec.output || null;
  } else if (spec.kind === "statement") {
    def.previousStatement = null;
    if (!spec.terminal) def.nextStatement = null;
  }

  Blockly.Blocks[type] = {
    init() {
      this.jsonInit(def);
      if (advancedFields.length > 0 && this.inputList.length > 1) {
        const advInput = this.inputList[this.inputList.length - 1];
        if (advInput && typeof advInput.setVisible === "function") {
          advInput.setVisible(false);
        }
      }
      if (type === "pokecon_vision_color") {
        const SwatchCls = _HsvSwatchClass;
        if (SwatchCls && this.inputList[0]) {
          const sw = new SwatchCls("#808080");
          this.inputList[0].insertFieldAt(0, sw, "HSV_SWATCH");
          const syncSwatch = () => {
            const nextCss = hsvRangeToCss(
              this.getFieldValue("H1"),
              this.getFieldValue("S1"),
              this.getFieldValue("V1"),
              this.getFieldValue("H2"),
              this.getFieldValue("S2"),
              this.getFieldValue("V2")
            );
            if (sw.getValue() !== nextCss) {
              sw.setValue(nextCss);
            }
          };
          syncSwatch();
          this.setOnChange(() => syncSwatch());
        }
      }
      if (type === "pokecon_unknown_block") {
        this.setWarningText("未導入の拡張ブロックです。保存時に元の JSON データは保持されます。");
      }
    },
  };
}

export function registerCatalogBlocks(
  catalog,
  assets,
  inputs,
  onOpenStickPopover,
  onOpenTemplatePopover,
  onOpenCropModal
) {
  if (Blockly?.Msg) {
    // 標準ブロックの日本語表記をカタログ側の「はい／いいえ」「文字」に統一する
    Blockly.Msg.LOGIC_BOOLEAN_TRUE = "はい";
    Blockly.Msg.LOGIC_BOOLEAN_FALSE = "いいえ";
    Blockly.Msg.TEXT_JOIN_TITLE_CREATEWITH = "文字をつなぐ";
  }
  setDynamicSources(assets, inputs);
  registerStickPadField(Blockly, onOpenStickPopover);
  registerTemplatePickerField(
    Blockly,
    onOpenTemplatePopover,
    () => _currentAssets.templates || []
  );
  registerCropPickerField(Blockly, onOpenCropModal);
  registerHsvSwatchField(Blockly);
  registerDynamicDropdownField();
  _specMap = new Map();
  const all = [...(catalog.blocks || []), ...(catalog.extensions || [])];
  for (const spec of all) {
    defineSingleBlock(spec);
  }
}

function defaultBlockShadow(type) {
  if (type === "controls_repeat_ext") {
    return {
      inputs: {
        TIMES: { shadow: { type: "math_number", fields: { NUM: 10 } } },
      },
    };
  }
  if (type === "pokecon_print") {
    return {
      inputs: {
        TEXT: { shadow: { type: "text", fields: { TEXT: "完了しました" } } },
      },
    };
  }
  if (type === "pokecon_discord") {
    return {
      inputs: {
        CONTENT: { shadow: { type: "text", fields: { TEXT: "お知らせ" } } },
      },
    };
  }
  return {};
}

export function buildToolbox(catalog, inputs) {
  const categories = catalog.categories || [];
  const contents = [];
  for (const cat of categories) {
    const items = [];
    for (const btn of cat.buttons || []) {
      items.push({
        kind: "button",
        text: btn.text,
        callbackKey: btn.callbackKey,
      });
    }
    for (const sec of cat.sections || []) {
      items.push({ kind: "label", text: `── ${sec.label} ──` });
      for (const btype of sec.blocks || []) {
        if (btype === "pokecon_input_get") {
          for (const inp of inputs || []) {
            items.push({
              kind: "block",
              type: btype,
              fields: { KEY: inp.key },
            });
          }
          if (!(inputs || []).length) {
            items.push({ kind: "block", type: btype });
          }
        } else {
          items.push({
            kind: "block",
            type: btype,
            ...defaultBlockShadow(btype),
          });
        }
      }
    }
    contents.push({
      kind: "category",
      name: cat.name,
      categorystyle: cat.id,
      cssConfig: {
        container: `pokecon-cat-${cat.id}`,
      },
      contents: items,
    });
  }
  return { kind: "categoryToolbox", contents };
}

export function injectCategoryIcons(catalog) {
  const categories = catalog.categories || [];
  for (const cat of categories) {
    if (!cat.icon) continue;
    const container = document.querySelector(`.pokecon-cat-${cat.id}`);
    if (!container) continue;
    const labelEl =
      container.querySelector(".blocklyTreeLabel") ||
      container.querySelector(".blocklyToolboxCategoryLabel");
    if (!labelEl || labelEl.previousElementSibling?.classList?.contains("px-cat-img")) {
      continue;
    }
    const img = document.createElement("img");
    img.className = "px-cat-img";
    img.src = `${ICON_BASE}${cat.icon}.png`;
    img.width = 22;
    img.height = 22;
    img.alt = "";
    img.decoding = "sync";
    labelEl.parentElement?.insertBefore(img, labelEl);
  }
}

export function createBlocklyTheme(mode) {
  const dark = mode === "dark";
  return Blockly.Theme.defineTheme(dark ? "pokecon_dark_v2" : "pokecon_light_v2", {
    base: Blockly.Themes.Zelos,
    categoryStyles: {
      cat_operate: { colour: "#2563EB" },
      cat_observe: { colour: "#0F766E" },
      cat_flow: { colour: "#15803D" },
      cat_data: { colour: "#B45309" },
      cat_parts: { colour: "#4338CA" },
      cat_ext: { colour: "#7C3AED" },
    },
    componentStyles: {
      workspaceBackgroundColour: dark ? "#14171D" : "#E9EEF5",
      toolboxBackgroundColour: dark ? "#1B2028" : "#F4F6FA",
      toolboxForegroundColour: dark ? "#EEF2F7" : "#1B2330",
      flyoutBackgroundColour: dark ? "#202632" : "#FFFFFF",
      flyoutForegroundColour: dark ? "#EEF2F7" : "#1B2330",
      flyoutOpacity: 1,
      scrollbarColour: dark ? "#435066" : "#B2C0D2",
      insertionMarkerColour: dark ? "#3B82F6" : "#2563EB",
    },
  });
}

export function buildQuickIndex(catalog) {
  const catColors = new Map((catalog.categories || []).map((c) => [c.id, c.colour]));
  const catNames = new Map((catalog.categories || []).map((c) => [c.id, c.name]));
  const sectionLabels = new Map();
  for (const cat of catalog.categories || []) {
    for (const sec of cat.sections || []) {
      const secLabel = String(sec.label || "").trim();
      if (!secLabel) continue;
      for (const btype of sec.blocks || []) {
        if (!sectionLabels.has(btype)) sectionLabels.set(btype, []);
        sectionLabels.get(btype).push(secLabel);
      }
    }
  }
  const all = [...(catalog.blocks || []), ...(catalog.extensions || [])];
  return all
    .filter((b) => b.type !== "pokecon_program" && b.type !== "pokecon_unknown_block")
    .map((b) => {
      const catName = catNames.get(b.category) || "";
      const secText = (sectionLabels.get(b.type) || []).join(" ");
      return {
        type: b.type,
        title: String(b.label || b.type).replace(/%[1-9]/g, "").replace(/\s+/g, " ").trim(),
        category: b.categoryLabel || catName,
        colour: b.colour || catColors.get(b.category) || "#2563EB",
        search: `${b.label || ""} ${b.type} ${b.tooltip || ""} ${b.categoryLabel || ""} ${catName} ${secText}`.toLowerCase(),
      };
    });
}
