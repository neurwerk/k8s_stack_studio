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
export const diarizationProfile = "nemotron-diarization-stream-v1";

export function nativeOperations(
  path: string, destination: GatewayDestination, profiles: GatewayProfile[], t: (key: string) => string,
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
      method: "post", path: "", summary: t("transcribe"),
      body: multipart({ file, model }, ["file", "model"]),
      successDescription: t("transcription"),
    });
  } else if (path.endsWith("/audio/speech")) {
    add("openai-audio-speech-v1", "audio-speech", {
      method: "post", path: "",
      summary: destination.profile_ids.includes("kokoro-audio-voices-v1") ? t("kokoro") : t("speech"),
      body: jsonBody({
        model, input: { type: "string" },
        voice: { type: "string", description: t("voice") },
      }, ["model", "input", "voice"]),
      successDescription: t("audioResult"),
    });
  } else if (path.endsWith("/audio/voices")) {
    add("kokoro-audio-voices-v1", "audio-voices", {
      method: "get", path: "", summary: t("voices"),
    });
  } else if (path.endsWith("/audio/speech/timestamps")) {
    add("silero-audio-timestamps-v1", "audio-speech-timestamps", {
      method: "post", path: "", summary: t("boundaries"),
      body: multipart({ file: { ...file, description: t("wav") } }, ["file"]),
    });
  } else if (/\/models\/[^/]+:extract$/.test(path)) {
    add("gliner-ner-v1", "ner-extract", {
      method: "post", path: "", summary: t("gliner"),
      body: jsonBody({ text: { type: "string" } }, ["text"], { text: "Ada visited Berlin." }),
    });
  } else if (/\/models\/[^/]+:predict$/.test(path)) {
    add("kserve-ner-v1", "ner-predict", {
      method: "post", path: "", summary: t("kserve"),
      description: t("instances"),
      body: jsonBody({
        instances: { type: "array", items: { type: "string" }, minItems: 1 },
      }, ["instances"], { instances: ["Ada visited Berlin."] }),
    });
  } else if (path.endsWith("/document")) {
    const documentSources = jsonBody({
      sources: {
        type: "array",
        minItems: 1,
        items: {
          type: "object",
          properties: {
            kind: { type: "string", enum: ["file"] },
            filename: { type: "string", description: t("filename"), example: "document.pdf" },
            base64_string: { type: "string", format: "byte" },
          },
          required: ["kind", "filename", "base64_string"],
        },
      },
    }, ["sources"]);
    const documentSourceLimits = t("docLimits");
    const taskId = {
      name: "task_id", in: "path", required: true,
      description: t("taskId"),
      schema: { type: "string", pattern: "^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$" },
    };

    const doclingOperations: (ApiOperation & { id: string })[] = [
      { id: "document-file", method: "post", path: "/file", summary: t("convertFiles"), body: documentFiles },
      { id: "document-source", method: "post", path: "/source", summary: t("convertBase"),
        body: documentSources, description: documentSourceLimits },
      { id: "document-file-async", method: "post", path: "/file/async", summary: t("queueFiles"), body: documentFiles,
        successDescription: t("conversionResult") },
      { id: "document-source-async", method: "post", path: "/source/async", summary: t("queueBase"),
        body: documentSources, description: documentSourceLimits,
        successDescription: t("conversionResult") },
      { id: "document-status", method: "get", path: "/status/{task_id}", summary: t("poll"), parameters: [taskId] },
      { id: "document-result", method: "get", path: "/result/{task_id}", summary: t("retrieve"), parameters: [taskId] },
    ];

    for (const spec of doclingOperations) add("docling-serve-v1", spec.id, spec);
  } else if (path.endsWith("/audio/diarization/stream")) {
    return { http, websocket: operation(diarizationProfile, "audio-diarization-stream") !== undefined };
  } else {
    return null;
  }
  return { http, websocket: false };
}
