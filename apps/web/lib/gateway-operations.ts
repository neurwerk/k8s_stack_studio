import type { GatewayDestination, GatewayProfile } from "@/lib/api/gateway";

export interface ApiOperation {
  method: "get" | "post";
  path: string;
  summary: string;
  description?: string;
  body?: Record<string, unknown>;
  parameters?: object[];
  successDescription?: string;
}

function requestBody(
  mediaType: string, properties: Record<string, unknown>, required: string[], example?: object,
) {
  return {
    required: true,
    content: {
      [mediaType]: { schema: { type: "object", properties, required }, ...(example ? { example } : {}) },
    },
  };
}

export const jsonBody = (properties: Record<string, unknown>, required: string[], example?: object) =>
  requestBody("application/json", properties, required, example);

const file = { type: "string", format: "binary" };
const multipart = (properties: Record<string, unknown>, required: string[]) =>
  requestBody("multipart/form-data", properties, required);
const documentFiles = multipart({ files: { type: "array", items: file, minItems: 1 } }, ["files"]);
const documentSources = jsonBody({
  sources: {
    type: "array",
    minItems: 1,
    items: {
      type: "object",
      properties: {
        kind: { type: "string", enum: ["file"] },
        base64_string: { type: "string", format: "byte" },
      },
      required: ["kind", "base64_string"],
    },
  },
}, ["sources"]);
const taskId = {
  name: "task_id", in: "path", required: true,
  description: "Use the task ID returned by an asynchronous conversion request.",
  schema: { type: "string", pattern: "^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$" },
};

const doclingOperations: (ApiOperation & { id: string })[] = [
  { id: "document-file", method: "post", path: "/file", summary: "Convert uploaded files", body: documentFiles },
  { id: "document-source", method: "post", path: "/source", summary: "Convert base64-encoded files", body: documentSources },
  { id: "document-file-async", method: "post", path: "/file/async", summary: "Queue conversion of uploaded files", body: documentFiles,
    successDescription: "Conversion task with a task ID for polling and retrieving the result." },
  { id: "document-source-async", method: "post", path: "/source/async", summary: "Queue conversion of base64-encoded files", body: documentSources,
    successDescription: "Conversion task with a task ID for polling and retrieving the result." },
  { id: "document-status", method: "get", path: "/status/{task_id}", summary: "Poll conversion status", parameters: [taskId] },
  { id: "document-result", method: "get", path: "/result/{task_id}", summary: "Retrieve a conversion result", parameters: [taskId] },
];

export const diarizationProfile = "nemotron-diarization-stream-v1";

export function nativeOperations(
  path: string, destination: GatewayDestination, profiles: GatewayProfile[],
): { http: ApiOperation[]; websocket: boolean } | null {
  function operation(profileId: string, id: string) {
    return profiles.find((profile) => profile.id === profileId && destination.profile_ids.includes(profile.id))
      ?.operations.find((item) => item.id === id && item.support !== "unsupported");
  }

  const http: ApiOperation[] = [];
  function add(profileId: string, id: string, spec: ApiOperation) {
    const qualified = operation(profileId, id);
    if (qualified) {
      http.push({ ...spec, description: [spec.description, ...qualified.limitations].filter(Boolean).join(" ") });
    }
  }

  // Schema 3 publishes exact native routes, except for the shared Docling prefix.
  // Require both an entitled route and the operation on its destination's profile.
  const model = { type: "string", enum: [destination.id], default: destination.id };
  if (path.endsWith("/audio/transcriptions")) {
    add("openai-audio-transcriptions-v1", "audio-transcriptions", {
      method: "post", path: "", summary: "Transcribe audio with Whisper",
      body: multipart({ file, model }, ["file", "model"]),
      successDescription: "Transcription in the requested response format.",
    });
  } else if (path.endsWith("/audio/speech")) {
    add("openai-audio-speech-v1", "audio-speech", {
      method: "post", path: "",
      summary: destination.profile_ids.includes("kokoro-audio-voices-v1") ? "Generate speech with Kokoro" : "Generate speech",
      body: jsonBody({
        model, input: { type: "string" },
        voice: { type: "string", description: "Choose an available voice from the assigned runtime." },
      }, ["model", "input", "voice"]),
      successDescription: "Generated audio in the requested format.",
    });
  } else if (path.endsWith("/audio/voices")) {
    add("kokoro-audio-voices-v1", "audio-voices", {
      method: "get", path: "", summary: "List Kokoro voices",
    });
  } else if (/\/models\/[^/]+:extract$/.test(path)) {
    add("gliner-ner-v1", "ner-extract", {
      method: "post", path: "", summary: "Extract named entities with GLiNER",
      body: jsonBody({ text: { type: "string" } }, ["text"], { text: "Ada visited Berlin." }),
    });
  } else if (path.endsWith("/document")) {
    for (const spec of doclingOperations) add("docling-serve-v1", spec.id, spec);
  } else if (path.endsWith("/audio/diarization/stream")) {
    return { http, websocket: operation(diarizationProfile, "audio-diarization-stream") !== undefined };
  } else {
    return null;
  }
  return { http, websocket: false };
}
