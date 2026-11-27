# FRIIS Multi-Agent Workflow

The main research workflow combines approved-document RAG with read-only, domain-specific data tools under one LangGraph supervisor. The planner selects only the required specialists; document and structured-data work can run concurrently, then evidence is joined and validated before synthesis. The separate `/api/v1/agent/ask` endpoint is an optional LangChain agent that can choose from the same approved tool domains, including approved-document search.

```mermaid
flowchart TD
    U[Analyst] --> API[API authentication and authorization]
    API --> MC[Load owner-scoped recent questions and active portfolio]
    MC --> P[Deterministic query planner]

    P -->|Clarification needed| C[Ask for clarification]
    P -->|Mandatory escalation| H[Create human handoff]
    P -->|Select up to 3 specialists| S[LangGraph Supervisor]

    S --> D[Document RAG: approved reports and policies]
    S --> M[Portfolio / Market tools: holdings and indicators]
    D --> J[Join specialist results]
    M --> J

    J -->|Risk specialist planned| R[Risk tools: asset assessments and escalation flags]
    J -->|No risk specialist planned| V[Check results and evidence]
    R --> V

    V -->|Correctable failure| F[Bounded reflection and retry]
    F --> V
    V --> E[Assemble and validate evidence]

    E -->|Insufficient, conflicting, or review required| H
    E -->|Sufficient evidence| Y[Azure OpenAI synthesis]
    Y -->|Valid citations| A[Attributed answer]
    Y -->|Synthesis or citation failure| H
    H --> HR[Human reviewer]
```

## Combined retrieval and tool boundaries

`POST /api/v1/queries` is the evidence-first path. It runs the vector and keyword document retriever alongside read-only portfolio or market analysis when the deterministic plan calls for both. The risk coordinator runs after its child analyses when planned. These operations return typed evidence to the supervisor; the model does not receive direct database credentials or authority to expand the caller's portfolio scope. The supervisor validates evidence provenance and citation IDs, then synthesizes one structured answer.

The optional tool-calling agent uses an explicit allowlist: portfolio summary, risk snapshot, market indicators, and approved policy-document search. Its endpoint requires an all-portfolios authorization grant. Each tool clamps row limits and emits a Langfuse tool span containing timing and result size only. The agent loop is capped at eight graph steps, and verbose framework debugging is disabled. The primary `/api/v1/queries` path remains the one that returns the structured answer contract and evidence citations.

## Stateful follow-up routing

Short-term session context is keyed by authenticated subject and session ID. It keeps at most six recent user questions and the active portfolio ID for 30 minutes; it does not store assistant answers or tool results. Pronoun and continuation follow-ups can reuse that portfolio scope and the last user question to select the relevant specialists or enrich the document retrieval query. The API checks the portfolio grant again on every submission, and specialists fetch current records again rather than treating prior results as current financial data. A new, unrelated question clears the remembered portfolio scope; users can also clear the session through `DELETE /api/v1/sessions/{session_id}/memory`.
