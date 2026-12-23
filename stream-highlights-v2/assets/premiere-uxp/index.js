const ppro = require("premierepro");
const { entrypoints, storage } = require("uxp");
const { localFileSystem } = storage;

const READY = "stream-highlights-ready.json";
const JOB_VERSION = 2;
const JOB_NAME = /^job-[0-9a-f]{32}\.json$/;
const EPISODE_ID = /^[a-z0-9][a-z0-9-]{0,63}$/;
const POLL_MS = 3000;
const TICKS_PER_SECOND = 254016000000;
const AUDIO_RATE = 48000;

let settings;
let worker;
let interval;
let polling = false;
let exportTimedOut = false;

function report(text) {
  const status = document.querySelector("#status");
  if (status) status.textContent = text;
}

function assert(condition, message) {
  if (!condition) throw new Error(message);
}

async function putJSON(folder, name, content) {
  const file = await folder.createFile(`${name}.tmp`, { overwrite: true });
  await file.write(JSON.stringify(content, null, 2));
  await folder.renameEntry(file, name, { overwrite: true });
}

async function settingsFromTokens() {
  const inboxToken = localStorage.getItem("stream-highlights-inbox");
  const presetToken = localStorage.getItem("stream-highlights-preset");
  if (!inboxToken || !presetToken) return undefined;
  const inbox = await localFileSystem.getEntryForPersistentToken(inboxToken);
  const preset = await localFileSystem.getEntryForPersistentToken(presetToken);
  assert(inbox.isFolder && preset.isFile, "Повторно выберите папку заданий и пресет.");
  return { inbox, preset };
}

async function saveSelection(which) {
  if (worker) {
    report("Дождитесь завершения текущего задания перед сменой настроек.");
    return;
  }
  try {
    const entry = which === "inbox"
      ? await localFileSystem.getFolder()
      : await localFileSystem.getFileForOpening({ types: ["epr"] });
    if (!entry) return;
    localStorage.setItem(`stream-highlights-${which}`, await localFileSystem.createPersistentToken(entry));
    settings = await settingsFromTokens();
    if (!settings) report("Выберите папку заданий и пресет экспорта.");
  } catch (error) {
    report(String(error));
  }
}

function absolutePath(value) {
  assert(typeof value === "string" && !/[\x00-\x1f]/.test(value), "Некорректный путь выпуска.");
  const path = value.replace(/\\/g, "/");
  const root = path.match(/^(?:[A-Za-z]:\/|\/\/[^/]+\/[^/]+\/|\/)/)?.[0];
  assert(root, "Путь выпуска должен быть абсолютным.");
  const parts = path.slice(root.length).split("/");
  assert(parts.every(part => part && part !== "." && part !== ".."), "Некорректный путь выпуска.");
  if (root !== "/") {
    assert(parts.every(part => !/[<>:"|?*]|[ .]$/.test(part)), "Некорректный путь выпуска.");
  }
  return path;
}

function validateEpisode(episode, jobId) {
  assert(typeof episode?.id === "string" && EPISODE_ID.test(episode.id), "Неверный идентификатор выпуска.");
  const project = absolutePath(episode.project);
  const bundle = project.slice(0, project.lastIndexOf("/"));
  assert(project === `${bundle}/${episode.id}.prproj`, "Некорректный путь проекта выпуска.");
  assert(absolutePath(episode.mp4) === `${bundle}/.premiere-jobs/${jobId}/${episode.id}.mp4`,
    "Некорректный путь MP4 задания.");
  assert(typeof episode.name === "string" && episode.name.trim()
    && [episode.frames, episode.width, episode.height].every(value => Number.isSafeInteger(value) && value > 0)
    && Array.isArray(episode.clips) && episode.clips.length && Array.isArray(episode.webcams)
    && Array.isArray(episode.audioTracks) && episode.audioTracks.length, "Некорректная секвенция в задании.");
  assert(episode.sampleTracks === undefined || (Array.isArray(episode.sampleTracks)
    && episode.sampleTracks.every(index => Number.isSafeInteger(index) && index >= 0 && index < episode.audioTracks.length)),
  "Некорректные дорожки с монтажом по сэмплам.");
}

function pathKey(path) {
  const normalized = path.replace(/\\/g, "/");
  return /^(?:[A-Za-z]:\/|\/\/)/.test(normalized) ? normalized.toLowerCase() : normalized;
}

async function verifyTrack(track, spans, rate, label, tolerance, mediaPaths) {
  assert(Array.isArray(spans), `Некорректная дорожка ${label} в задании.`);
  const clips = await track.getTrackItems(ppro.Constants.TrackItemType.CLIP, false);
  assert(clips.length === spans.length, `Количество клипов на ${label} не совпало.`);
  if (!clips.length) return;
  assert(!(await track.isMuted()), `Дорожка ${label} выключена.`);

  const items = [];
  for (const clip of clips) {
    items.push({ clip, at: (await clip.getStartTime()).seconds * rate });
  }
  items.sort((first, second) => first.at - second.at);
  const expected = [...spans].sort((first, second) => first.at - second.at);
  for (let index = 0; index < items.length; index++) {
    const { clip, at } = items[index];
    const span = expected[index];
    assert([span.in, span.out, span.at].every(value => Number.isSafeInteger(value) && value >= 0)
      && span.in < span.out, `Некорректный интервал на ${label} в задании.`);
    const speed = span.replay === true ? 0.5 : 1;
    const end = (await clip.getEndTime()).seconds * rate;
    const expectedEnd = span.at + (span.out - span.in) / speed;
    assert(Math.abs(at - span.at) < tolerance && Math.abs(end - expectedEnd) < tolerance,
      `Границы клипа на ${label} не совпали на ${(span.at / rate).toFixed(4)} с.`);
    const reportedSpeed = await clip.getSpeed();
    assert((Math.abs(reportedSpeed - speed) < 0.001 || Math.abs(reportedSpeed / 100 - speed) < 0.001)
      && !(await clip.isSpeedReversed()), `Скорость клипа на ${label} не совпала на ${(span.at / rate).toFixed(4)} с.`);
    assert(!(await clip.isDisabled()), `Клип на ${label} выключен на ${(span.at / rate).toFixed(4)} с.`);

    const sourceIn = (await clip.getInPoint()).seconds * rate;
    const sourceOut = (await clip.getOutPoint()).seconds * rate;
    // Check reported source time and the retimed coordinate systems used for speed changes.
    const sourceFactors = span.replay === true ? [1, speed, 1 / speed] : [1];
    assert(sourceFactors.some(factor => Math.abs(sourceIn * factor - span.in) < tolerance
      && Math.abs(sourceOut * factor - span.out) < tolerance),
    `Исходные границы клипа на ${label} не совпали на ${(span.at / rate).toFixed(4)} с.`);

    const item = ppro.ClipProjectItem.cast(await clip.getProjectItem());
    const path = await item.getMediaFilePath();
    if (!mediaPaths.has(path)) {
      assert(path && !(await item.isOffline()), `Медиа офлайн — ${path || label}`);
      mediaPaths.add(path);
    }
  }
}

async function verifySequence(sequence, episode, fps) {
  const videoTolerance = 0.02;
  const audioTolerance = 0.51;
  const timebase = Number(await sequence.getTimebase());
  assert(timebase === Math.round(TICKS_PER_SECOND / fps), "FPS секвенции не совпал.");
  const end = (await sequence.getEndTime()).seconds * fps;
  assert(Math.abs(end - episode.frames) < videoTolerance, "Длительность секвенции не совпала.");
  const rect = await sequence.getFrameSize();
  assert(rect.width === episode.width && rect.height === episode.height, "Размер секвенции не совпал.");

  const mediaPaths = new Set();
  const videoTracks = await sequence.getVideoTrackCount();
  assert(videoTracks >= (episode.webcams.length ? 2 : 1), "В секвенции не хватает видеодорожек.");
  const videoSpans = [episode.clips, episode.webcams];
  for (let index = 0; index < videoTracks; index++) {
    const spans = videoSpans[index] ?? [];
    await verifyTrack(await sequence.getVideoTrack(index), spans, fps, `V${index + 1}`, videoTolerance, mediaPaths);
  }
  const audioTracks = await sequence.getAudioTrackCount();
  assert(audioTracks >= episode.audioTracks.length, "В секвенции не хватает звуковых дорожек.");
  for (let index = 0; index < audioTracks; index++) {
    const spans = episode.audioTracks[index] ?? [];
    const samples = episode.sampleTracks?.includes(index);
    await verifyTrack(await sequence.getAudioTrack(index), spans, samples ? AUDIO_RATE : fps, `A${index + 1}`,
      samples ? 1.01 : audioTolerance, mediaPaths);
  }
}

async function exportSequence(sequence, output, presetPath, durationSeconds) {
  const event = ppro.Constants.OperationCompleteEvent.EXPORT_MEDIA_COMPLETE;
  const { SUCCESS, CANCELLED } = ppro.Constants.OperationCompleteState;
  let handle;
  const finished = new Promise(resolve => { handle = resolve; });
  const timeoutMs = Math.min(2147483647, Math.max(30 * 60 * 1000, durationSeconds * 10 * 1000));
  const timeout = Symbol("export timeout");
  let timer;
  ppro.EventManager.addGlobalEventListener(event, handle, false);
  try {
    const deadline = new Promise(resolve => { timer = setTimeout(() => resolve(timeout), timeoutMs); });
    const encoder = ppro.EncoderManager.getManager();
    const accepted = (async () => {
      assert(await encoder.exportSequence(sequence, ppro.Constants.ExportType.IMMEDIATELY, output, presetPath, true),
        "Premiere отклонил или отменил экспорт MP4.");
    })();
    const completed = finished.then(result => {
      assert(result?.state !== CANCELLED, "Premiere отменил экспорт MP4.");
      assert(result?.state === SUCCESS, "Premiere сообщил об ошибке экспорта MP4.");
    });
    const result = await Promise.race([Promise.all([accepted, completed]), deadline]);
    if (result === timeout) {
      exportTimedOut = true;
      throw new Error("Premiere не подтвердил завершение экспорта. Проверьте его состояние и перезагрузите панель.");
    }
  } finally {
    clearTimeout(timer);
    ppro.EventManager.removeGlobalEventListener(event, handle, false);
  }
}

async function findOpenProject(path) {
  for (const viewId of await ppro.ProjectUtils.getProjectViewIds()) {
    const project = await ppro.ProjectUtils.getProjectFromViewId(viewId);
    if (project?.path && pathKey(project.path) === pathKey(path)) return project;
  }
}

async function exportEpisode(episode, jobId, fps, preset, onExporting) {
  validateEpisode(episode, jobId);
  const alreadyOpen = await findOpenProject(episode.project);
  const options = new ppro.OpenProjectOptions().setShowLocateFileDialog(false)
    .setShowConvertProjectDialog(false).setShowWarningDialog(false).setAddToMRUList(false);
  const project = alreadyOpen ?? await ppro.Project.open(episode.project, options);
  assert(project?.path && pathKey(project.path) === pathKey(episode.project), "Premiere не открыл нужный проект.");
  try {
    const sequences = await project.getSequences();
    assert(sequences.length === 1 && sequences[0].name === episode.name, "Premiere не нашёл секвенцию выпуска.");
    const [sequence] = sequences;
    await verifySequence(sequence, episode, fps);
    if ((await project.getActiveSequence())?.name !== sequence.name) {
      assert(await project.openSequence(sequence), "Premiere не открыл секвенцию выпуска.");
      if ((await project.getActiveSequence())?.name !== sequence.name) {
        assert(await project.setActiveSequence(sequence), "Premiere не активировал секвенцию выпуска.");
      }
    }
    assert(await project.save(), "Premiere не сохранил проект.");
    const extension = await ppro.EncoderManager.getExportFileExtension(sequence, preset.nativePath);
    assert(typeof extension === "string" && extension.toLowerCase().replace(/^\./, "") === "mp4",
      "Выберите пресет с контейнером MP4.");
    await onExporting();
    await exportSequence(sequence, episode.mp4, preset.nativePath, episode.frames / fps);
  } finally {
    // A timed-out export may still be using the project.
    if (!alreadyOpen && !exportTimedOut) {
      try {
        const closeOptions = new ppro.CloseProjectOptions().setPromptIfDirty(false).setSaveWorkspace(false);
        await project.close(closeOptions);
      } catch (error) {
        console.warn(`Premiere не закрыл проект ${episode.id}`, error);
      }
    }
  }
}

async function runJob(inbox, entry, preset) {
  const id = entry.name.slice(0, -5);
  const statusName = `${id}.result.json`;
  const result = { version: JOB_VERSION, id, state: "running", episodes: [] };
  await putJSON(inbox, statusName, result);
  try {
    const job = JSON.parse(await entry.read());
    assert(job?.id === id && Array.isArray(job.episodes) && job.episodes.length > 0, "Некорректное задание.");
    assert(job.version === JOB_VERSION, "Версия задания устарела. Поставьте проект в очередь снова.");
    assert(typeof job.fps === "string" && /^\d+(?:\/\d+)?$/.test(job.fps), "Некорректный FPS задания.");
    const [numerator, denominator = 1] = job.fps.split("/").map(Number);
    const fps = numerator / denominator;
    assert(Number.isFinite(fps) && fps >= 1 && fps <= 120, "Некорректный FPS задания.");
    const ids = job.episodes.map(episode => episode?.id);
    assert(new Set(ids).size === ids.length, "В задании повторяется идентификатор выпуска.");
    for (const episode of job.episodes) {
      const current = { id: episode?.id, state: "opening", project: episode?.project, mp4: episode?.mp4 };
      result.episodes.push(current);
      await putJSON(inbox, statusName, result);
      try {
        report(`Premiere проверяет проект ${current.id}`);
        await exportEpisode(episode, id, fps, preset, async () => {
          current.state = "exporting";
          await putJSON(inbox, statusName, result);
          report(`Premiere экспортирует ${current.id}`);
        });
        current.state = "exported";
      } catch (error) {
        current.state = "failed";
        current.error = String(error);
        if (exportTimedOut) throw error;
      }
      await putJSON(inbox, statusName, result);
    }
    result.state = "finished";
  } catch (error) {
    result.state = "failed";
    result.error = String(error);
  }
  await putJSON(inbox, statusName, result);
  if (result.state === "failed") {
    report(result.error);
    return;
  }
  const exported = result.episodes.filter(episode => episode.state === "exported").length;
  report(`Premiere экспортировал ${exported} из ${result.episodes.length} выпусков.`);
}

async function poll() {
  if (!settings || polling || exportTimedOut) return;
  polling = true;
  try {
    const selection = settings;
    const { inbox, preset } = selection;
    await putJSON(inbox, READY, {
      version: JOB_VERSION, sampleAudio: true, time: new Date().toISOString(), inbox: inbox.nativePath, preset: preset.name,
    });
    if (worker) return;
    const entries = await inbox.getEntries();
    if (settings !== selection) return;
    const names = new Set(entries.map(entry => entry.name));
    const next = entries.find(entry => entry.isFile && JOB_NAME.test(entry.name)
      && !names.has(entry.name.replace(/\.json$/, ".result.json")));
    if (!next) {
      if (document.querySelector("#status")?.textContent.startsWith("Выберите")) {
        report(`Готов к экспорту. Папка заданий — ${inbox.nativePath}`);
      }
      return;
    }
    worker = runJob(inbox, next, preset).catch(error => report(String(error)))
      .finally(() => { worker = undefined; });
  } finally {
    polling = false;
  }
}

function startPanel() {
  document.querySelector("#inbox").onclick = () => saveSelection("inbox");
  document.querySelector("#preset").onclick = () => saveSelection("preset");
  if (interval) return;
  settingsFromTokens().then(value => { settings = value; }).catch(error => report(String(error)));
  interval = setInterval(() => poll().catch(error => report(String(error))), POLL_MS);
}

entrypoints.setup({
  plugin: { destroy() { clearInterval(interval); } },
  panels: { exports: { show: startPanel } },
});
