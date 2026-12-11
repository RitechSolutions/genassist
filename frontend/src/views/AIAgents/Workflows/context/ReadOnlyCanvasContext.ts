import { createContext, useContext } from "react";

// True on a canvas that only shows a workflow, such as a template's page. Blocks hide their editing controls there.
export const ReadOnlyCanvasContext = createContext(false);

export const useReadOnlyCanvas = () => useContext(ReadOnlyCanvasContext);
