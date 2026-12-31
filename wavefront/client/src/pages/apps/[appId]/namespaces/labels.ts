export const NOT_ENFORCED = 'This deployment does not enforce namespaces: everyone can use every namespace.';

const ACRONYMS: Record<string, string> = { llm: 'LLM', tts: 'TTS', stt: 'STT', api: 'API', oauth: 'OAuth' };

/** 'llm_config' -> 'LLM config' */
export const kindLabel = (kind: string): string => {
  const words = kind.split('_').map((word) => ACRONYMS[word] ?? word);
  return words.join(' ').replace(/^./, (first) => first.toUpperCase());
};
