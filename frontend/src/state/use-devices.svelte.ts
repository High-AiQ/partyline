/** The owner-scoped computer list is supplied by the chat socket. */
import type { ScreenDevice } from "../lib/helper-api";
import { pairedDevices } from "./paired-devices.svelte.js";

export function useScreenDevices(): { readonly list: ScreenDevice[] } {
  return {
    get list() {
      return pairedDevices.devices;
    },
  };
}
