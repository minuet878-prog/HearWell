import { openFoldsForJump, setUpGuideSplit } from "./guide.js";

const row = document.querySelector(".guide-cards");
if (row) setUpGuideSplit(row);
else openFoldsForJump();
