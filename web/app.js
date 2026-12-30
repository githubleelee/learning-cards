const byId = (id) => document.getElementById(id);

const OFFLINE = '连不上程序。请确认 app.py 还在运行，然后再点一次。';
// 首次打开时页面上还没有按钮可点
const OFFLINE_AT_LOAD = '连不上程序。请确认 app.py 还在运行，然后刷新页面。';
const MISMATCH = '页面和程序对不上，可能是程序没重启。请重新启动 app.py，再刷新页面。';
// 首页没有可以接着学的内容时写什么
const NOTHING_NEXT = {
  empty: '还没有资料，先导入一份。',
  making: '卡片还没有生成好，可以在“导入资料”里看进度。',
  finished: '每一节都学过了，可以从大纲里重看。',
};
// 还没生成好的节
const PENDING = { waiting: '等待生成', running: '正在生成', failed: '生成失败' };
const STATES = { untouched: '未接触', learning: '学习中', mastered: '已掌握', shaky: '需巩固' };

let next; // 首页“继续”指向的那一节
let deck; // 卡片页上正在做的这一叠：一节的卡，或一组练习题
let index = 0;
let busy = false;
const errorBox = byId('error');

// 内容由大模型生成，只能用 textContent 写进页面；公式交给 KaTeX 画
function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

const FORMULA = /\$\$([^$]+)\$\$|\$([^$]+)\$/g;

function formula(className, source, displayMode) {
  const node = el('span', className);
  katex.render(source, node, {
    displayMode,
    throwOnError: false, // 写错的公式显示原文
    errorColor: 'currentColor',
    trust: false,
    strict: 'ignore',
  });
  return node;
}

// 和 el 一样，只是文字里的 $...$ 显示成公式
function rich(tag, className, text) {
  const node = el(tag, className);
  const texts = text.split(FORMULA); // 普通文字、独立公式、行内公式，三个一组
  const inButton = tag === 'button' || className === 'clamp';
  for (let i = 0; i + 1 < texts.length; i += 3) {
    const source = texts[i + 1] || texts[i + 2];
    const math = formula('math', source, false);
    // 紧挨着公式的标点放进公式里，免得单独掉到另一行
    const [before] = /[（“‘《(]*$/.exec(texts[i]);
    const [after] = /^[，。；：、！？）”’》,.;:!?)]*/.exec(texts[i + 3]);
    math.prepend(before);
    math.append(after);
    texts[i + 3] = texts[i + 3].slice(after.length);
    if (inButton) {
      // 按钮的名字不会算上公式，要另外写出来读屏才念得到
      math.setAttribute('role', 'img');
      math.setAttribute('aria-label', `${before}${source.replace(/[\\{}]+/g, ' ').trim()}${after}`);
    }
    node.append(texts[i].slice(0, texts[i].length - before.length), math);
    node.classList.add('has-math');
  }
  node.append(texts.at(-1));
  return node;
}

// 整段都是 $$...$$ 的是独立公式
function paragraph(text) {
  const display = /^\$\$([^$]+)\$\$$/.exec(text);
  if (!display) return rich('p', '', text);
  const node = el('p', 'formula');
  node.append(formula('', display[1], true));
  return node;
}

// 行内公式平时整个不换行。超过半行的可以在等号、加号这些地方换行；
// 其中有一块比整行还宽时，这个公式单独占一行，在自己的区域里左右滑动。列表里的 .clamp 会截断，不用管
function fitFormulas() {
  for (const node of document.querySelectorAll('.screen:not([hidden]) :not(.clamp) > .math')) {
    node.classList.remove('loose', 'wide');
    const style = getComputedStyle(node.parentElement);
    const room = node.parentElement.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
    if (node.getBoundingClientRect().width <= room / 2) continue;
    node.classList.add('loose');
    // 写错的公式显示的是原文，没有 .katex-base，可以在任意位置换行
    const pieces = [...node.querySelectorAll('.katex-base')];
    if (pieces.some((piece) => piece.offsetWidth > room)) node.classList.replace('loose', 'wide');
  }
}

window.addEventListener('resize', fitFormulas);
// 字体第一次用到时才下载，换上以后宽度会变
document.fonts.addEventListener('loadingdone', fitFormulas);

// 各接口返回内容的形状。缺字段多半是旧程序配了新网页，不能当正常情况
const isBool = (value) => typeof value === 'boolean';
const isText = (value) => typeof value === 'string';
const isInt = Number.isInteger;
const isState = (value) => isText(value) && value in STATES;
const orNull = (check) => (value) => value === null || check(value);
const listOf = (check) => (value) => Array.isArray(value) && value.every(check);
const shape = (fields) => (value) =>
  typeof value === 'object' && value !== null && Object.keys(fields).every((key) => fields[key](value[key]));

const NEXT = orNull(shape({ family: isText, chapter: isText, title: isText, card: isInt, total: isInt, started: isBool }));
const HOME = shape({
  placeholder: isBool,
  state: (value) => value === 'learning' || value in NOTHING_NEXT,
  topic: orNull(isText),
  next: NEXT,
  practice: orNull(shape({ at: orNull(isInt), total: orNull(isInt) })),
});
const FAMILY = shape({
  family: isText,
  title: isText,
  status: (value) => value === 'ready' || value in PENDING,
  error: orNull(isText),
  state: isState,
  current: isBool,
});
const TOPIC = shape({ topic: isText, chapters: listOf(shape({ title: isText, families: listOf(FAMILY) })) });
const OUTLINE = shape({ topics: listOf(TOPIC) });
const QUESTION = shape({
  id: isText,
  question: isText,
  options: listOf(isText),
  answer: isInt,
  explanation: isText,
  picked: orNull(isInt),
});
const IMAGE = shape({ file: isText, alt: isText, note: isText });
const EXPLAIN = shape({
  type: isText,
  concept: isText,
  title: isText,
  body: isText,
  image: (value) => value === undefined || IMAGE(value),
});
const CARD = (value) => (shape({ type: (type) => type === 'check' })(value) ? QUESTION : EXPLAIN)(value);
const SECTION = shape({ family: isText, summary: listOf(isText), cards: listOf(CARD), card: isInt, done: isBool });
const PRACTICE = shape({ practice: isInt, questions: listOf(QUESTION), at: isInt });
const SAVED = shape({});
const ANSWERED = shape({ picked: isInt });
const FINISHED = shape({ next: NEXT });
const RESULT = shape({ correct: isInt, total: isInt, concepts: listOf(shape({ name: isText, state: isState })) });

// message 是直接给用户看的中文
class Failure extends Error {}

// 服务端给的说明，出现时原样显示；没有它的失败多半是程序没重启
function noticeIn(text) {
  try {
    const { notice } = JSON.parse(text);
    return isText(notice) ? notice : null;
  } catch {
    return null;
  }
}

// 带 body 的是保存，不带的是读取。body 是文件时按原样上传
async function api(path, valid, body) {
  const saving = body && !path.startsWith('/api/import');
  const fail = (message) => new Failure(saving ? `没有保存上。${message}` : message);
  const file = body instanceof Blob;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 10000);
  let response;
  let text;
  try {
    response = await fetch(path, {
      signal: controller.signal,
      ...(body && {
        method: 'POST',
        headers: { 'Content-Type': file ? 'application/octet-stream' : 'application/json' },
        body: file ? body : JSON.stringify(body),
      }),
    });
    text = await response.text();
  } catch {
    throw fail(OFFLINE);
  } finally {
    clearTimeout(timer);
  }
  const notice = response.ok ? null : noticeIn(text);
  if (notice) throw new Failure(notice);
  if (!response.ok) throw fail(`请求失败（${response.status}），可能是程序没重启。请重新启动 app.py，再刷新页面。`);
  try {
    const data = JSON.parse(text);
    if (!valid(data)) throw new Error(`${path} 返回的字段不对`);
    return data;
  } catch (error) {
    console.error(error, text);
    throw fail(MISMATCH);
  }
}

// 不是 api() 抛出来的就是脚本自己出错了，原文只进控制台
function describe(error) {
  if (error instanceof Failure) return error.message;
  console.error(error);
  return MISMATCH;
}

// 有底部按钮的画面把提示放在按钮上方，其余放在内容最上面
async function showError(message) {
  // 连着失败时先撤掉停一下再放回去，看得出又失败了一次，读屏也会重新念
  if (!errorBox.hidden) {
    errorBox.hidden = true;
    await new Promise((resolve) => setTimeout(resolve, 200));
  }
  const screen = document.querySelector('.screen:not([hidden])');
  const footer = screen.querySelector('.actions');
  errorBox.textContent = message;
  errorBox.hidden = false;
  if (footer) {
    footer.prepend(errorBox);
  } else {
    const scroller = screen.querySelector('.scroll');
    scroller.prepend(errorBox);
    scroller.scrollTop = 0;
  }
}

// 一次只处理一个操作，连点不会跳两张
async function act(task) {
  if (busy) return;
  busy = true;
  try {
    await task();
    errorBox.hidden = true;
  } catch (error) {
    await showError(describe(error));
  }
  busy = false;
}

function onClick(node, task) {
  node.addEventListener('click', () => act(task));
}

function show(id) {
  for (const screen of document.querySelectorAll('.screen')) screen.hidden = screen.id !== id;
}

function toTop(scroller, heading) {
  scroller.scrollTop = 0;
  heading.focus({ preventScroll: true });
}

function renderHome(data) {
  next = data.next;
  byId('placeholder').hidden = data.placeholder !== true;
  byId('topic').textContent = data.topic || '';
  byId('topic').hidden = data.topic === null;
  // 一份资料都没有时只留“导入资料”
  byId('open-wrong').hidden = byId('open-outline').hidden = data.state === 'empty';
  const { practice } = data;
  byId('open-practice').hidden = practice === null;
  byId('practice-step').textContent = practice && practice.total !== null ? ` [${practice.at + 1}/${practice.total}]` : '';
  byId('all-done').hidden = next !== null;
  byId('all-done').textContent = NOTHING_NEXT[data.state] || '';
  byId('position').hidden = next === null;
  byId('start').hidden = next === null;
  if (next === null) return;
  byId('position').textContent = `${next.chapter} / ${next.title}`;
  if (next.started) byId('position').append(' ', el('span', 'accent', `[${next.card + 1}/${next.total}]`));
  byId('start').textContent = next.started ? '继续' : '开始学';
}

async function goHome(focusId = 'start') {
  renderHome(await api('/api/home', HOME));
  show('home');
  // 全部学完时“开始学”是藏起来的，没有资料时连“大纲”也是
  [byId(focusId), byId('open-outline'), byId('open-import')].find((button) => !button.hidden).focus();
}

async function goOutline() {
  const { topics } = await api('/api/outline', OUTLINE);
  // 只有一个主题时名字在图例上面，多于一个时各自当分段标题
  const single = topics.length === 1;
  byId('outline-topic').hidden = !single;
  byId('outline-topic').textContent = single ? topics[0].topic : '';
  byId('chapters').replaceChildren(...topics.flatMap((topic) => [
    ...(single ? [] : [el('h2', '', topic.topic)]),
    ...topic.chapters.flatMap((chapter, i) => [
      label('h3', `${String(i + 1).padStart(2, '0')} ${chapter.title}`),
      ...chapter.families.map(familyRow),
    ]),
  ]));
  show('outline');
  toTop(byId('outline').querySelector('.scroll'), byId('outline-title'));
}

// 带“# ”的小标题，读屏时不念井号
function label(tag, text) {
  const node = el(tag, 'label');
  const hash = el('span', '', '# ');
  hash.setAttribute('aria-hidden', 'true');
  node.append(hash, text);
  return node;
}

function stateMark(state) {
  const mark = el('span', `state ${state}`);
  mark.setAttribute('role', 'img');
  mark.setAttribute('aria-label', STATES[state]);
  return mark;
}

// 能点开的行末尾都有“›”，读屏时不念
function arrow() {
  const mark = el('span', 'arrow', '›');
  mark.setAttribute('aria-hidden', 'true');
  return mark;
}

function familyRow(family) {
  if (family.status !== 'ready') {
    const row = el('div', 'row pending');
    row.append(stateMark(family.state), el('span', '', family.title), el('span', 'status', PENDING[family.status]));
    return row;
  }
  const row = el('button', 'row');
  row.type = 'button';
  row.append(stateMark(family.state), el('span', '', family.title));
  if (family.current) row.append(el('span', 'accent', '[当前]'));
  row.append(arrow());
  onClick(row, () => openSection(family.family));
  return row;
}

async function openSection(key) {
  const section = await api(`/api/section?family=${key}`, SECTION);
  const review = section.done; // 学完的节重看时不记进度
  await showCard({
    cards: section.cards,
    step: '下一张',
    last: review ? '回到大纲' : '完成本节',
    exit: '退出本节',
    save: review ? null : (card) => api('/api/progress', SAVED, { family: section.family, card }),
    answer: (card, picked) => api('/api/answer', ANSWERED, { card: card.id, picked }),
    finish: review ? goOutline : () => finishSection(section),
    leave: review ? goOutline : () => goHome(),
  }, review ? 0 : section.card);
}

// 首页和结束页的入口相同：有没做完的组先问一下，没有就直接出一组
async function openPractice() {
  const { practice } = await api('/api/home', HOME);
  if (practice === null) return goHome();
  if (practice.total === null) return newPractice();
  byId('practice-at').textContent = `上次停在第 ${practice.at + 1} 题，共 ${practice.total} 题。`;
  show('practice');
  toTop(byId('practice').querySelector('.scroll'), byId('practice-title'));
}

async function newPractice() {
  await startPractice(await api('/api/practice', PRACTICE, {}), 0);
}

async function resumePractice() {
  const data = await api('/api/practice', PRACTICE);
  await startPractice(data, data.at);
}

function startPractice({ practice, questions }, at) {
  return showCard({
    cards: questions.map((question) => ({ ...question, type: 'check' })),
    step: '下一题',
    last: '完成练习',
    exit: '退出练习',
    save: (card) => api('/api/progress', SAVED, { practice, card }),
    answer: (card, picked) => api('/api/answer', ANSWERED, { card: card.id, picked, practice }),
    finish: () => finishPractice(practice),
    leave: () => goHome('open-practice'),
  }, at);
}

async function loadImage(url, alt) {
  const image = el('img');
  image.src = url;
  image.alt = alt;
  // 手机断网时图片请求可能一直挂着，不设时限的话按钮会一直点不动
  let timer;
  try {
    await Promise.race([image.decode(), new Promise((_, reject) => (timer = setTimeout(reject, 10000)))]);
  } catch {
    throw new Failure(OFFLINE);
  } finally {
    clearTimeout(timer);
  }
  return image;
}

// svg 要插进页面里，里面的 currentColor 才会跟着配色变
async function loadSvg(url, alt) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 10000);
  let text;
  try {
    const response = await fetch(url, { signal: controller.signal });
    if (!response.ok) throw new Error(`${url} ${response.status}`);
    text = await response.text();
  } catch {
    throw new Failure(OFFLINE);
  } finally {
    clearTimeout(timer);
  }
  const parsed = new DOMParser().parseFromString(text, 'image/svg+xml');
  if (parsed.querySelector('parsererror')) throw new Failure('这张卡的图打不开，图片文件可能是坏的。');
  const drawing = parsed.documentElement;
  drawing.setAttribute('role', 'img');
  drawing.setAttribute('aria-label', alt);
  return drawing;
}

async function loadFigure({ file, alt, note }) {
  const url = `/demo-images/${encodeURIComponent(file)}`;
  const figure = el('figure');
  figure.append(await (file.endsWith('.svg') ? loadSvg : loadImage)(url, alt), rich('figcaption', '', note));
  return figure;
}

// 进度保存成功才翻过去。图先取回来再画，画出来时高度已经定了，页面不会跳
async function showCard(target, position) {
  const card = target.cards[position];
  const figure = card.image ? await loadFigure(card.image) : null;
  if (target.save) await target.save(position);
  deck = target;
  index = position;
  const total = deck.cards.length;
  show('study');
  byId('exit').setAttribute('aria-label', deck.exit);
  // 重练和看讲解卡只有一张，不显示进度
  byId('track').hidden = byId('count').hidden = Boolean(deck.single);
  byId('count').textContent = deck.single ? '' : `${index + 1}/${total}`;
  byId('bar').style.width = `${((index + 1) / total) * 100}%`;
  byId('next').textContent = index + 1 < total ? deck.step : deck.last;
  byId('next').hidden = card.type === 'check' && card.picked === null;
  const heading = card.type === 'check' ? renderCheck(card) : renderExplain(card, figure);
  fitFormulas();
  toTop(byId('card'), heading);
}

function renderExplain(card, figure) {
  const heading = rich('h1', 'title', card.title);
  heading.tabIndex = -1;
  const paragraphs = card.body.split('\n\n').map(paragraph);
  byId('card').replaceChildren(el('p', 'label', card.concept), heading, ...paragraphs, ...(figure ? [figure] : []));
  return heading;
}

// 节内、练习、重练、错题详情共用。card.order 是显示顺序，里面放原始下标；
// buttons 按原始下标存放，所以 picked 和 answer 不受打乱影响
function renderCheck(card, box = byId('card')) {
  const heading = rich('h1', 'question', card.question);
  heading.tabIndex = -1;
  const result = el('div', 'result');
  result.tabIndex = -1;
  const order = card.order || [...card.options.keys()];
  const buttons = [];
  for (const i of order) {
    const button = rich('button', 'option', card.options[i]);
    button.type = 'button';
    onClick(button, async () => {
      card.picked = (await deck.answer(card, i)).picked;
      reveal(card, buttons, result);
      byId('next').hidden = false;
      // 小屏上解析常在可视区域之外，聚焦会把它滚出来
      result.focus();
    });
    buttons[i] = button;
  }
  box.replaceChildren(heading, ...order.map((i) => buttons[i]), result);
  if (card.picked !== null) reveal(card, buttons, result);
  return heading;
}

function reveal(card, buttons, result) {
  buttons.forEach((button, i) => {
    button.disabled = true;
    const marks = [];
    if (i === card.answer) {
      button.classList.add('correct');
      marks.push('正确答案');
    }
    if (i === card.picked) {
      if (i !== card.answer) button.classList.add('wrong');
      marks.push('你选的');
    }
    if (marks.length) button.append(el('span', 'mark', marks.join(' · ')));
  });
  // browsing 是在错题详情里翻看，不是刚答完，不写对错
  if (!card.browsing) result.append(el('p', 'verdict', card.picked === card.answer ? '答对了' : '答错了'));
  result.append(rich('p', '', card.explanation));
  if (card.browsing && card.corrected) result.append(el('p', 'later', '后来答对过'));
  fitFormulas();
}

async function finishSection(section) {
  const { next: following } = await api('/api/progress', FINISHED, { family: section.family, done: true });
  next = following;
  byId('summary').replaceChildren(...section.summary.map((text) => rich('li', '', text)));
  byId('again').hidden = next === null;
  if (next) byId('again').textContent = `再来一节：${next.title}`;
  // 没有下一节时“做一组练习”就是主按钮
  byId('drill').className = next ? 'secondary' : 'primary';
  show('end');
  fitFormulas();
  toTop(byId('end').querySelector('.scroll'), byId('end-title'));
}

async function finishPractice(practice) {
  const { correct, total, concepts } = await api('/api/progress', RESULT, { practice, done: true });
  byId('score').textContent = `答对 ${correct} 道，共 ${total} 道`;
  byId('concepts').replaceChildren(...concepts.map(({ name, state }) => {
    const line = el('div', 'concept');
    line.append(stateMark(state), el('span', '', name));
    return line;
  }));
  show('result');
  toTop(byId('result').querySelector('.scroll'), byId('result-title'));
}

// 错题本开始：这一段不许出现计数，check.py 第 8 项会查
const WRONG_QUESTION = (value) =>
  QUESTION(value) && shape({ concept: isText, picked: isInt, corrected: isBool, explain: EXPLAIN })(value);
const WRONG = shape({ chapters: listOf(shape({ title: isText, questions: listOf(WRONG_QUESTION) })) });

let detail; // 详情页上的这道题
let listScroll = 0; // 从详情回到列表时还原滚动位置

async function openWrong(scroll = 0) {
  const { chapters } = await api('/api/wrong', WRONG);
  byId('wrong-empty').hidden = Boolean(chapters[0]);
  byId('wrong-hint').hidden = !chapters[0];
  byId('wrong-list').replaceChildren(...chapters.flatMap((chapter) => {
    const hash = el('span', '', '# ');
    hash.setAttribute('aria-hidden', 'true');
    const title = el('h2', 'label');
    title.append(hash, chapter.title);
    return [title, ...chapter.questions.map(wrongRow)];
  }));
  show('wrong');
  byId('wrong').querySelector('.scroll').scrollTop = scroll;
  byId('wrong-title').focus({ preventScroll: true });
}

function wrongRow(question) {
  const row = el('button', 'row wrong-row');
  row.type = 'button';
  const text = el('span', 'wrong-text');
  text.append(rich('span', 'clamp', question.question));
  if (question.corrected) text.append(el('span', 'later', '后来答对过'));
  row.append(text, arrow());
  onClick(row, () => {
    listScroll = byId('wrong').querySelector('.scroll').scrollTop;
    return openDetail(question.id);
  });
  return row;
}

// 每次都重新读，重练回来看到的是最新状态
async function openDetail(id) {
  const { chapters } = await api('/api/wrong', WRONG);
  detail = chapters.flatMap((chapter) => chapter.questions).find((question) => question.id === id);
  const heading = renderCheck({ ...detail, browsing: true }, byId('detail-body'));
  show('detail');
  fitFormulas();
  toTop(byId('detail-body'), heading);
}

// 打乱显示顺序，碰巧和原来一样就倒过来
function shuffled(options) {
  const order = options.map((_, i) => [Math.random(), i]).sort((a, b) => a[0] - b[0]).map((pair) => pair[1]);
  if (order.every((original, shown) => original === shown)) order.reverse();
  return order;
}

function startRedo() {
  // 同一次重练重复提交只记一次。手机经局域网访问时没有 crypto.randomUUID
  const redo = `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
  const { id } = detail;
  return showCard({
    cards: [{ ...detail, type: 'check', picked: null, order: shuffled(detail.options) }],
    single: true,
    last: '回到错题本',
    exit: '退出重练',
    answer: (card, picked) => api('/api/answer', ANSWERED, { card: card.id, picked, redo }),
    finish: () => openWrong(listScroll),
    leave: () => openDetail(id),
  }, 0);
}

// 看讲解卡不发请求、不记进度
function readExplain() {
  const back = () => {
    show('detail');
    byId('read').focus();
  };
  return showCard({
    cards: [detail.explain],
    single: true,
    last: '回到这道题',
    exit: '回到这道题',
    finish: back,
    leave: back,
  }, 0);
}

onClick(byId('open-wrong'), () => openWrong());
onClick(byId('see-wrong'), () => openWrong());
onClick(byId('close-wrong'), () => goHome('open-wrong'));
onClick(byId('close-detail'), () => openWrong(listScroll));
onClick(byId('retry'), startRedo);
onClick(byId('read'), readExplain);
// 错题本结束

// 导入页
const isCounts = (value) => shape({})(value) && Object.values(value).every(isInt);
const REVIEWED = shape({ changes: isInt, cards: isInt, questions: isInt, points: isInt, rechecked: isInt });
const RECORD = shape({
  source: isText,
  pages: listOf(isInt),
  models: listOf(isText),
  started: orNull(isText),
  ended: orNull(isText),
  calls: isCounts,
  retried: isInt,
  usage_unknown: isInt,
  tokens: isCounts,
  sections: isCounts,
  questions: isCounts,
  reviewed: (value) => value === undefined || REVIEWED(value),
});
const DRAFT = shape({
  stage: isText,
  error: orNull(isText),
  material: orNull(
    shape({ name: isText, total: isInt, count: isInt, selected: isText, empty: isText, chars: isInt }),
  ),
  outline: orNull(
    shape({ topic: isText, unused: isText, chapters: listOf(shape({ title: isText, families: listOf(isText) })) }),
  ),
});
const IMPORTED = (value) =>
  TOPIC(value) && shape({ id: isInt, active: isBool, note: orNull(isText), record: RECORD })(value);
const READY = shape({ model: isText, active: isBool, draft: orNull(DRAFT), topics: listOf(IMPORTED) });
const DEMO = shape({ message: isText, record: orNull(RECORD) });
// 没有密钥，或者是从别的设备打开的：只有一句说明
const MESSAGE_ONLY = shape({ message: isText });
const BY_MODE = { ready: READY, demo: DEMO, nokey: MESSAGE_ONLY, remote: MESSAGE_ONLY };
const IMPORT = (value) => shape({ mode: isText })(value) && (BY_MODE[value.mode] || (() => false))(value);

const MAX_FILE = 30 * 1024 * 1024;
const POLL = 2000;
let importTimer;
let importTurn = 0; // 只认最后一次请求的结果，查询的旧结果不能盖掉刚点出来的新状态
let importLost = false; // 上一次自动查询失败了，提示已经挂着
const drawn = {}; // 各部分上次画的内容。没变就不重画，免得正要点的按钮或勾选被换掉

async function loadImport(path = '/api/import', body) {
  const turn = ++importTurn;
  clearTimeout(importTimer);
  try {
    const data = await api(path, IMPORT, body);
    if (turn === importTurn) drawImport(data);
  } finally {
    // 失败了也接着查，否则页面会一直停在“正在生成”
    if (turn === importTurn) importTimer = setTimeout(watchImport, POLL);
  }
}

async function openImport() {
  await loadImport();
  show('import');
  toTop(byId('import').querySelector('.scroll'), byId('import-title'));
}

async function watchImport() {
  if (byId('import').hidden || !drawn.active) return;
  try {
    await loadImport();
    if (importLost) errorBox.hidden = true;
    importLost = false;
  } catch (error) {
    if (byId('import').hidden || importLost) return;
    importLost = true;
    await showError(describe(error));
  }
}

// 点按钮发出去的操作，做完把焦点放到有变化的地方
async function importStep(path, body, focusId = 'draft') {
  await loadImport(path, body);
  importLost = false;
  byId(focusId).focus({ preventScroll: true });
}

function redraw(id, data, build) {
  const text = JSON.stringify(data);
  if (drawn[id] === text) return;
  drawn[id] = text;
  const focused = document.activeElement.id;
  byId(id).replaceChildren(...build());
  if (focused && document.activeElement.id !== focused) byId(focused)?.focus({ preventScroll: true });
}

function drawImport(data) {
  const ready = data.mode === 'ready';
  drawn.active = ready && data.active;
  byId('import-message').hidden = ready;
  byId('import-message').textContent = data.message || '';
  byId('import-form').hidden = !ready;
  redraw('draft', [data.mode, data.model, data.draft], () => (ready && data.draft ? draftNodes(data) : []));
  redraw('imported', [data.topics, data.record], () => {
    if (ready) return data.topics.flatMap(importedNodes);
    return data.mode === 'demo' ? demoNodes(data.record) : [];
  });
}

function button(className, text, task) {
  const node = el('button', className, text);
  node.type = 'button';
  onClick(node, task);
  return node;
}

function errorNodes(message) {
  return message ? [el('p', 'error', message)] : [];
}

function draftNodes({ model, draft }) {
  const { stage, material, outline, error } = draft;
  if (stage === 'reading') return [el('p', '', '正在读取资料……')];
  if (!material) return errorNodes(error);
  const nodes = [
    el('h2', '', material.name),
    el('p', 'record', `共 ${material.total} 页，选中 ${material.count} 页（${material.selected}），总字数 ${material.chars}`),
    el('p', 'record', material.empty ? `没有文字的页：${material.empty}` : '选中的页都有文字'),
  ];
  if (stage === 'read') {
    nodes.push(
      el('p', '', `下一步会把这几页的文字发给 DeepSeek（${model}），会产生费用。`),
      ...errorNodes(error),
      button('primary', '生成大纲', () => importStep('/api/import/outline', {})),
    );
  } else if (outline) {
    nodes.push(...outlineNodes(outline));
  } else {
    nodes.push(el('p', '', '正在生成大纲……'));
  }
  return nodes;
}

function outlineNodes(outline) {
  const boxes = [];
  const chapters = outline.chapters.map((chapter) => {
    const line = el('label', 'choice');
    const box = el('input');
    box.type = 'checkbox';
    box.checked = true;
    boxes.push(box);
    const text = el('span');
    text.append(chapter.title, ...chapter.families.map((title) => el('span', 'later', title)));
    line.append(box, text);
    return line;
  });
  return [
    label('h3', '大纲'),
    el('h4', '', outline.topic),
    ...(outline.unused ? [el('p', 'record', `大纲没有用到的页：${outline.unused}`)] : []),
    ...chapters,
    el('p', 'hint', '去掉不想学的章，再开始生成。会产生费用。'),
    button('primary', '开始生成', () =>
      importStep('/api/import/start', { chapters: [...boxes.keys()].filter((i) => boxes[i].checked) }, 'import-title')),
  ];
}

function importedNodes(topic) {
  const waiting = topic.chapters.some((chapter) => chapter.families.some((family) => family.status === 'waiting'));
  return [
    el('h2', '', topic.topic),
    ...errorNodes(topic.note),
    ...(waiting && !topic.active
      ? [button('primary', '继续生成', () => importStep('/api/import/resume', { topic: topic.id }, 'import-title'))]
      : []),
    ...topic.chapters.flatMap((chapter) => [label('h3', chapter.title), ...chapter.families.flatMap(importedRow)]),
    ...recordNodes(topic.record),
  ];
}

function importedRow(family) {
  if (family.status === 'ready') {
    const row = button('row', '', () => openSection(family.family));
    row.id = `made-${family.family}`;
    row.append(el('span', '', family.title), el('span', 'status accent', '可以学'));
    return [row];
  }
  const row = el('div', 'row pending');
  row.append(el('span', '', family.title), el('span', 'status', PENDING[family.status]));
  if (family.status !== 'failed') return [row];
  const retry = button('plain', '重试', () => importStep('/api/import/resume', { family: family.family }, 'import-title'));
  retry.setAttribute('aria-label', `重试：${family.title}`);
  row.append(retry);
  return [row, el('p', 'hint', family.error)];
}

function recordNodes(record) {
  const { calls, tokens, questions } = record;
  const total = Object.values(calls).reduce((sum, count) => sum + count, 0);
  const time = (text) => (text ? text.slice(0, 16).replace('T', ' ') : '');
  return [
    label('h3', '生成记录'),
    ...[
      `资料：${record.source}，用了 ${record.pages.length} 页`,
      `模型：${record.models.join('、')}`,
      `时间：${time(record.started)} 到 ${time(record.ended)}`,
      `调用 ${total} 次：出大纲 ${calls.outline}，写卡片 ${calls.write}，重写整节 ${calls.rewrite}，独立重做 ${calls.verify}，重写题目 ${calls.repair}`,
      `token：输入 ${tokens.hit + tokens.miss}（其中命中缓存 ${tokens.hit}），输出 ${tokens.output}（其中思考 ${tokens.reasoning}）`,
      ...(record.usage_unknown ? [`另有 ${record.usage_unknown} 次调用中途断开，用量未知，没有算进 token`] : []),
      `题目：出了 ${questions.written} 道，重写过 ${questions.rewritten} 道（共 ${questions.rewrites} 次），丢弃 ${questions.dropped} 道，入库 ${questions.stored} 道`,
      ...(questions.unused ? [`另有 ${questions.unused} 道因为整节没做成或中途停下，没有入库`] : []),
    ].map((text) => el('p', 'record', text)),
  ];
}

function demoNodes(record) {
  if (!record) return [el('p', '', '这份内容是占位的，没有生成记录。')];
  const lines = ['预先生成，不是现场生成'];
  if (record.reviewed) {
    const { changes, cards, questions, points, rechecked } = record.reviewed;
    lines.push(
      `生成后人工核对，修改了 ${changes} 处（讲解卡 ${cards} 张，题目 ${questions} 道，要点 ${points} 条），其中 ${rechecked} 道题重新做了独立重做`,
    );
  }
  return [...recordNodes(record), ...lines.map((text) => el('p', 'record', text))];
}

onClick(byId('open-import'), openImport);
onClick(byId('close-import'), () => goHome('open-import'));
onClick(byId('read-file'), () => {
  const file = byId('import-file').files[0];
  if (!file) throw new Failure('请先选一份资料。');
  if (file.size > MAX_FILE) throw new Failure('文件超过了 30 MB，请拆小一点再导入。');
  const query = new URLSearchParams({ name: file.name, pages: byId('import-pages').value });
  return importStep(`/api/import/read?${query}`, file);
});

onClick(byId('start'), () => openSection(next.family));
onClick(byId('again'), () => openSection(next.family));
onClick(byId('next'), () => (index + 1 < deck.cards.length ? showCard(deck, index + 1) : deck.finish()));
onClick(byId('exit'), () => deck.leave());
onClick(byId('back'), () => goHome());
onClick(byId('home-again'), () => goHome());
onClick(byId('open-practice'), openPractice);
onClick(byId('drill'), openPractice);
onClick(byId('resume'), resumePractice);
onClick(byId('redo'), newPractice);
onClick(byId('close-practice'), () => goHome('open-practice'));
onClick(byId('open-outline'), goOutline);
onClick(byId('close-outline'), () => goHome('open-outline'));
onClick(byId('open-settings'), () => {
  show('settings');
  byId('settings-title').focus();
});
onClick(byId('close-settings'), () => goHome('open-settings'));

for (const radio of document.querySelectorAll('input[name="theme"]')) {
  radio.checked = radio.value === document.documentElement.dataset.theme;
  radio.addEventListener('change', () => {
    document.documentElement.dataset.theme = radio.value;
    try {
      localStorage.setItem('theme', radio.value);
    } catch {
      // 隐私模式下可能存不了，本次照常生效
    }
  });
}

async function load() {
  try {
    renderHome(await api('/api/home', HOME));
    show('home');
  } catch (error) {
    // 还没有任何画面，放在“正在加载”原来的位置
    const message = describe(error);
    errorBox.textContent = message === OFFLINE ? OFFLINE_AT_LOAD : message;
    errorBox.hidden = false;
    byId('notice').after(errorBox);
  }
  byId('notice').hidden = true;
}

load();
