import { createContext } from 'react';

/** The worst problem on each block (by block id), for the mark the canvas draws on it. */
export const BlockProblemsContext = createContext<ReadonlyMap<string, 'error' | 'warning'>>(new Map());
