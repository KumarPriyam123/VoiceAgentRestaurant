// Prints the env keys this app reads, as JSON. Used by the repo drift test.
import { envSchema } from "../src/env.js";

process.stdout.write(JSON.stringify(Object.keys(envSchema.shape).sort()));
