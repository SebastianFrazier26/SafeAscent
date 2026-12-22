export const OPEN_METEO_URL = 'https://open-meteo.com/';
export const OPEN_METEO_LICENCE_URL = 'https://open-meteo.com/en/licence';
export const OPEN_METEO_CREDIT = 'Weather data by Open-Meteo.com';
// Open-Meteo's CC BY 4.0 terms require saying the data were changed; scores and summaries are
// computed from it.
export const OPEN_METEO_CHANGES = 'adapted';
// Year of the ERA5 reanalysis pull. Update with the next Professional-window fetch.
export const C3S_YEAR = 2026;
// Copernicus product licence notice for modified C3S data (ERA5 reanalysis reaches us through
// Open-Meteo). Wording from the licence as remembered on 2026-12-22: the licence PDF linked from
// open-meteo.com/en/licence returned 404 that day, so the owner's reviewer should confirm it.
export const C3S_CREDIT = `Contains modified Copernicus Climate Change Service information ${C3S_YEAR}`;
export const C3S_DISCLAIMER =
  'Neither the European Commission nor ECMWF is responsible for any use that may be made of the Copernicus information or data it contains.';

export const MAP_CUSTOM_ATTRIBUTION = [
  `<a href="${OPEN_METEO_URL}" target="_blank" rel="noopener noreferrer">${OPEN_METEO_CREDIT}</a> (<a href="${OPEN_METEO_LICENCE_URL}" target="_blank" rel="noopener noreferrer">CC BY 4.0</a>, ${OPEN_METEO_CHANGES})`,
  C3S_CREDIT,
];
