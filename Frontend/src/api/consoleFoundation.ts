import { APIClient } from './client'
import {
  ConsoleRuntimeFactsSchema,
  type ConsoleRuntimeFacts,
} from '@/contracts/consoleFoundation'

export class ConsoleFoundationAPI extends APIClient {
  async getRuntimeFacts(): Promise<ConsoleRuntimeFacts> {
    const raw = await this.get<unknown>('/v1/console/runtime-facts')
    const parsed = ConsoleRuntimeFactsSchema.safeParse(raw)
    if (!parsed.success) {
      throw new Error(
        `Console runtime facts schema mismatch: ${parsed.error.errors.map((item) => item.message).join(', ')}`,
      )
    }
    return parsed.data
  }
}

export const consoleFoundationAPI = new ConsoleFoundationAPI()
