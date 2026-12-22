"""Migrações do schema do banco.

Cada migração é uma lista de comandos SQL (um comando por item) e é aplicada
uma única vez, em ordem. A posição na lista define a versão: MIGRATIONS[0] leva
o banco da versão 0 para a 1, e assim por diante.

REGRA: nunca edite uma migração já aplicada; acrescente uma nova ao fim.
"""

import hashlib

from intel.db import schema_version, transaction
from intel.sources import ensure_source

MIGRATIONS = [
    # v1: investigações
    [
        """
        CREATE TABLE investigation (
            id          INTEGER PRIMARY KEY,
            name        TEXT NOT NULL COLLATE NOCASE UNIQUE,
            description TEXT NOT NULL DEFAULT '',
            status      TEXT NOT NULL DEFAULT 'active'
                        CHECK (status IN ('active', 'paused', 'archived')),
            created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            updated_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
        )
        """,
    ],
    # v2: autorização individual de provedores externos e registro de uso (cota)
    [
        """
        CREATE TABLE provider_consent (
            provider   TEXT PRIMARY KEY,
            enabled    INTEGER NOT NULL DEFAULT 0 CHECK (enabled IN (0, 1)),
            changed_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
        )
        """,
        """
        CREATE TABLE usage_event (
            id               INTEGER PRIMARY KEY,
            provider         TEXT NOT NULL,
            unit             TEXT NOT NULL,
            amount           INTEGER NOT NULL CHECK (amount > 0),
            occurred_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            investigation_id INTEGER REFERENCES investigation(id),
            note             TEXT NOT NULL DEFAULT ''
        )
        """,
        "CREATE INDEX idx_usage_event_lookup ON usage_event(provider, unit, occurred_at)",
    ],
    # v3: buscas e resultados (candidatos a fonte; o texto é dado não confiável)
    [
        """
        CREATE TABLE search_run (
            id               INTEGER PRIMARY KEY,
            provider         TEXT NOT NULL,
            query            TEXT NOT NULL,
            params           TEXT NOT NULL DEFAULT '{}',
            investigation_id INTEGER REFERENCES investigation(id),
            ran_at           TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            total_hits       INTEGER NOT NULL DEFAULT 0
        )
        """,
        """
        CREATE TABLE search_hit (
            id           INTEGER PRIMARY KEY,
            run_id       INTEGER NOT NULL REFERENCES search_run(id) ON DELETE CASCADE,
            external_id  TEXT NOT NULL,
            kind         TEXT NOT NULL,
            url          TEXT NOT NULL,
            target_url   TEXT,
            title        TEXT NOT NULL DEFAULT '',
            text         TEXT NOT NULL DEFAULT '',
            author       TEXT NOT NULL DEFAULT '',
            published_at TEXT,
            score        INTEGER,
            UNIQUE (run_id, external_id)
        )
        """,
        "CREATE INDEX idx_search_hit_run ON search_hit(run_id)",
    ],
    # v4: escopo temporal persistente e catálogo global de documentos.
    [
        "ALTER TABLE investigation ADD COLUMN since_date TEXT",
        "ALTER TABLE investigation ADD COLUMN until_date TEXT",
        "ALTER TABLE investigation ADD COLUMN date_mode TEXT NOT NULL DEFAULT 'strict' CHECK (date_mode IN ('strict', 'priority'))",
        """
        CREATE TABLE search_document (
            id           INTEGER PRIMARY KEY,
            provider     TEXT NOT NULL,
            external_id  TEXT NOT NULL,
            kind         TEXT NOT NULL,
            url          TEXT NOT NULL,
            target_url   TEXT,
            title        TEXT NOT NULL DEFAULT '',
            text         TEXT NOT NULL DEFAULT '',
            author       TEXT NOT NULL DEFAULT '',
            published_at TEXT,
            score        INTEGER,
            first_seen_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            last_seen_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            UNIQUE(provider, external_id)
        )
        """,
        "ALTER TABLE search_hit ADD COLUMN document_id INTEGER REFERENCES search_document(id)",
        """
        INSERT OR IGNORE INTO search_document
            (provider, external_id, kind, url, target_url, title, text, author, published_at, score)
        SELECT r.provider, h.external_id, h.kind, h.url, h.target_url, h.title, h.text,
               h.author, h.published_at, h.score
        FROM search_hit h JOIN search_run r ON r.id = h.run_id
        ORDER BY h.id
        """,
        """
        UPDATE search_hit
        SET document_id = (
            SELECT d.id FROM search_document d
            JOIN search_run r ON r.provider = d.provider
            WHERE r.id = search_hit.run_id AND d.external_id = search_hit.external_id
            LIMIT 1
        )
        """,
        "CREATE INDEX idx_search_hit_document ON search_hit(document_id)",
        "CREATE INDEX idx_search_document_provider_date ON search_document(provider, published_at)",
    ],
    # v5: índice textual local FTS5, mantido em sincronia com search_document.
    [
        "CREATE VIRTUAL TABLE search_document_fts USING fts5(title, text, author, content='search_document', content_rowid='id', tokenize='unicode61')",
        """
        CREATE TRIGGER search_document_ai AFTER INSERT ON search_document BEGIN
            INSERT INTO search_document_fts(rowid, title, text, author)
            VALUES (new.id, new.title, new.text, new.author);
        END
        """,
        """
        CREATE TRIGGER search_document_ad AFTER DELETE ON search_document BEGIN
            INSERT INTO search_document_fts(search_document_fts, rowid, title, text, author)
            VALUES ('delete', old.id, old.title, old.text, old.author);
        END
        """,
        """
        CREATE TRIGGER search_document_au AFTER UPDATE ON search_document BEGIN
            INSERT INTO search_document_fts(search_document_fts, rowid, title, text, author)
            VALUES ('delete', old.id, old.title, old.text, old.author);
            INSERT INTO search_document_fts(rowid, title, text, author)
            VALUES (new.id, new.title, new.text, new.author);
        END
        """,
        "INSERT INTO search_document_fts(search_document_fts) VALUES ('rebuild')",
    ],
    # v6: fontes normalizadas e cadeia de conhecimento rastreável.
    [
        """
        CREATE TABLE research_source (
            id           INTEGER PRIMARY KEY,
            canonical_key TEXT NOT NULL UNIQUE,
            name         TEXT NOT NULL,
            source_type  TEXT NOT NULL DEFAULT 'unknown',
            base_url     TEXT,
            created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
        )
        """,
        "ALTER TABLE search_document ADD COLUMN source_id INTEGER REFERENCES research_source(id)",
        "ALTER TABLE search_document ADD COLUMN updated_at TEXT",
        "ALTER TABLE search_document ADD COLUMN collected_at TEXT",
        "ALTER TABLE search_document ADD COLUMN content_hash TEXT",
        "ALTER TABLE search_document ADD COLUMN language TEXT",
        "ALTER TABLE search_document ADD COLUMN country_context TEXT",
        "UPDATE search_document SET collected_at = COALESCE(last_seen_at, first_seen_at)",
        """
        CREATE TABLE evidence (
            id                         INTEGER PRIMARY KEY,
            investigation_id           INTEGER NOT NULL REFERENCES investigation(id),
            document_id                INTEGER NOT NULL REFERENCES search_document(id),
            excerpt                    TEXT NOT NULL CHECK (length(trim(excerpt)) > 0),
            evidence_type              TEXT NOT NULL CHECK (evidence_type IN (
                'problem_report', 'product_complaint', 'feature_request',
                'negative_experience', 'positive_experience', 'self_promotion',
                'product_launch', 'institutional_information', 'opinion_hypothesis'
            )),
            theme                      TEXT NOT NULL DEFAULT '',
            problem                    TEXT NOT NULL DEFAULT '',
            associated_date            TEXT,
            context                    TEXT NOT NULL DEFAULT '',
            limitations                TEXT NOT NULL DEFAULT '',
            classification_confidence  REAL CHECK (
                classification_confidence IS NULL OR
                (classification_confidence >= 0 AND classification_confidence <= 1)
            ),
            review_status              TEXT NOT NULL DEFAULT 'candidate' CHECK (
                review_status IN ('candidate', 'needs_review', 'accepted', 'rejected')
            ),
            quote_hash                 TEXT NOT NULL,
            created_at                 TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            updated_at                 TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            UNIQUE (document_id, investigation_id, quote_hash),
            UNIQUE (id, investigation_id)
        )
        """,
        "CREATE INDEX idx_evidence_investigation ON evidence(investigation_id, id)",
        "CREATE INDEX idx_evidence_document ON evidence(document_id)",
        "CREATE INDEX idx_evidence_type ON evidence(investigation_id, evidence_type)",
        """
        CREATE TABLE claim (
            id               INTEGER PRIMARY KEY,
            investigation_id INTEGER NOT NULL REFERENCES investigation(id),
            text             TEXT NOT NULL CHECK (length(trim(text)) > 0),
            claim_kind        TEXT NOT NULL DEFAULT 'hypothesis' CHECK (
                claim_kind IN ('fact', 'inference', 'hypothesis')
            ),
            status            TEXT NOT NULL DEFAULT 'draft' CHECK (
                status IN ('draft', 'needs_review', 'supported', 'contradicted', 'insufficient')
            ),
            created_at        TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            updated_at        TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            UNIQUE (id, investigation_id)
        )
        """,
        "CREATE INDEX idx_claim_investigation ON claim(investigation_id, id)",
        """
        CREATE TABLE claim_evidence (
            claim_id          INTEGER NOT NULL,
            evidence_id       INTEGER NOT NULL,
            investigation_id  INTEGER NOT NULL,
            relation           TEXT NOT NULL CHECK (relation IN ('supports', 'contradicts', 'context')),
            rationale          TEXT NOT NULL DEFAULT '',
            created_at         TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            PRIMARY KEY (claim_id, evidence_id, relation),
            FOREIGN KEY (claim_id, investigation_id)
                REFERENCES claim(id, investigation_id) ON DELETE CASCADE,
            FOREIGN KEY (evidence_id, investigation_id)
                REFERENCES evidence(id, investigation_id) ON DELETE CASCADE
        )
        """,
        "CREATE INDEX idx_claim_evidence_evidence ON claim_evidence(evidence_id)",
        """
        CREATE TABLE conclusion (
            id               INTEGER PRIMARY KEY,
            investigation_id INTEGER NOT NULL REFERENCES investigation(id),
            text             TEXT NOT NULL CHECK (length(trim(text)) > 0),
            conclusion_type  TEXT NOT NULL DEFAULT 'finding' CHECK (
                conclusion_type IN ('finding', 'assessment', 'opportunity', 'recommendation')
            ),
            status            TEXT NOT NULL DEFAULT 'draft' CHECK (
                status IN ('draft', 'needs_review', 'accepted', 'rejected')
            ),
            confidence        REAL CHECK (confidence IS NULL OR (confidence >= 0 AND confidence <= 1)),
            created_at        TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            updated_at        TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            UNIQUE (id, investigation_id)
        )
        """,
        "CREATE INDEX idx_conclusion_investigation ON conclusion(investigation_id, id)",
        """
        CREATE TABLE conclusion_claim (
            conclusion_id     INTEGER NOT NULL,
            claim_id          INTEGER NOT NULL,
            investigation_id  INTEGER NOT NULL,
            relation           TEXT NOT NULL CHECK (relation IN ('supports', 'qualifies', 'contradicts')),
            position           INTEGER NOT NULL DEFAULT 0 CHECK (position >= 0),
            created_at         TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            PRIMARY KEY (conclusion_id, claim_id),
            FOREIGN KEY (conclusion_id, investigation_id)
                REFERENCES conclusion(id, investigation_id) ON DELETE CASCADE,
            FOREIGN KEY (claim_id, investigation_id)
                REFERENCES claim(id, investigation_id) ON DELETE CASCADE
        )
        """,
        "CREATE INDEX idx_conclusion_claim_claim ON conclusion_claim(claim_id)",
    ],
    # v7: execuções de pesquisa e tarefas sequenciais retomáveis.
    [
        """
        CREATE TABLE orchestration_run (
            id               INTEGER PRIMARY KEY,
            investigation_id INTEGER NOT NULL REFERENCES investigation(id),
            plan_hash        TEXT NOT NULL,
            plan_json        TEXT NOT NULL,
            status           TEXT NOT NULL DEFAULT 'pending' CHECK (
                status IN ('pending', 'running', 'paused', 'completed', 'failed')
            ),
            created_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            updated_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            started_at       TEXT,
            finished_at      TEXT,
            last_error       TEXT,
            UNIQUE (investigation_id, plan_hash)
        )
        """,
        "CREATE INDEX idx_orchestration_run_investigation ON orchestration_run(investigation_id, id)",
        "CREATE INDEX idx_orchestration_run_status ON orchestration_run(status, updated_at)",
        """
        CREATE TABLE orchestration_task (
            id               INTEGER PRIMARY KEY,
            run_id           INTEGER NOT NULL REFERENCES orchestration_run(id) ON DELETE CASCADE,
            task_key         TEXT NOT NULL,
            sequence         INTEGER NOT NULL CHECK (sequence > 0),
            task_type        TEXT NOT NULL,
            facet_id         TEXT NOT NULL,
            facet            TEXT NOT NULL,
            provider         TEXT NOT NULL,
            query            TEXT NOT NULL CHECK (length(trim(query)) > 0),
            tags             TEXT NOT NULL DEFAULT 'both',
            result_limit     INTEGER NOT NULL CHECK (result_limit BETWEEN 1 AND 50),
            page             INTEGER NOT NULL DEFAULT 0 CHECK (page >= 0),
            since_date       TEXT,
            until_date       TEXT,
            date_mode        TEXT NOT NULL DEFAULT 'strict' CHECK (date_mode IN ('strict', 'priority')),
            payload_json     TEXT NOT NULL,
            status           TEXT NOT NULL DEFAULT 'pending' CHECK (
                status IN ('pending', 'running', 'completed', 'failed', 'skipped')
            ),
            attempts         INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
            max_attempts     INTEGER NOT NULL DEFAULT 3 CHECK (max_attempts BETWEEN 1 AND 10),
            result_json      TEXT,
            last_error       TEXT,
            created_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            updated_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            started_at       TEXT,
            finished_at      TEXT,
            UNIQUE (run_id, task_key),
            UNIQUE (run_id, sequence)
        )
        """,
        "CREATE INDEX idx_orchestration_task_run_status ON orchestration_task(run_id, status, sequence)",
        "CREATE INDEX idx_orchestration_task_status ON orchestration_task(status, updated_at)",
    ],
    # v8: vincula uma busca salva à tarefa que a executou para evitar duplicar
    # registros locais quando o processo cai após persistir os resultados.
    [
        "ALTER TABLE search_run ADD COLUMN orchestration_task_id INTEGER REFERENCES orchestration_task(id) ON DELETE SET NULL",
        "CREATE UNIQUE INDEX idx_search_run_orchestration_task ON search_run(orchestration_task_id) WHERE orchestration_task_id IS NOT NULL",
    ],
    # v9: auditoria das análises determinísticas e metadados da classificação.
    [
        """
        CREATE TABLE analysis_run (
            id                         INTEGER PRIMARY KEY,
            investigation_id           INTEGER NOT NULL REFERENCES investigation(id) ON DELETE CASCADE,
            classifier_name             TEXT NOT NULL,
            classifier_version          TEXT NOT NULL,
            status                      TEXT NOT NULL DEFAULT 'running' CHECK (
                status IN ('running', 'completed', 'failed')
            ),
            started_at                  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            finished_at                 TEXT,
            documents_found             INTEGER NOT NULL DEFAULT 0 CHECK (documents_found >= 0),
            documents_examined          INTEGER NOT NULL DEFAULT 0 CHECK (documents_examined >= 0),
            documents_excluded_temporal INTEGER NOT NULL DEFAULT 0 CHECK (documents_excluded_temporal >= 0),
            documents_without_candidate INTEGER NOT NULL DEFAULT 0 CHECK (documents_without_candidate >= 0),
            evidence_created            INTEGER NOT NULL DEFAULT 0 CHECK (evidence_created >= 0),
            evidence_existing            INTEGER NOT NULL DEFAULT 0 CHECK (evidence_existing >= 0),
            error                       TEXT NOT NULL DEFAULT '',
            UNIQUE (id, investigation_id)
        )
        """,
        "CREATE INDEX idx_analysis_run_investigation ON analysis_run(investigation_id, id)",
        "ALTER TABLE evidence ADD COLUMN analysis_run_id INTEGER REFERENCES analysis_run(id) ON DELETE SET NULL",
        "ALTER TABLE evidence ADD COLUMN classifier_name TEXT NOT NULL DEFAULT 'manual'",
        "ALTER TABLE evidence ADD COLUMN classifier_version TEXT NOT NULL DEFAULT 'manual'",
        "ALTER TABLE evidence ADD COLUMN classification_method TEXT NOT NULL DEFAULT 'manual'",
        "ALTER TABLE evidence ADD COLUMN matched_terms_json TEXT NOT NULL DEFAULT '[]'",
    ],
    # v10: entidades competitivas, relações por investigação e fatos com evidência.
    [
        """
        CREATE TABLE competitor (
            id             INTEGER PRIMARY KEY,
            canonical_key TEXT NOT NULL UNIQUE,
            name           TEXT NOT NULL CHECK (length(trim(name)) > 0),
            primary_domain TEXT UNIQUE,
            created_at     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            updated_at     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
        )
        """,
        """
        CREATE TABLE competitor_alias (
            id            INTEGER PRIMARY KEY,
            competitor_id INTEGER NOT NULL REFERENCES competitor(id) ON DELETE CASCADE,
            alias         TEXT NOT NULL CHECK (length(trim(alias)) > 0),
            alias_key     TEXT NOT NULL CHECK (length(trim(alias_key)) > 0),
            created_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            UNIQUE (competitor_id, alias_key)
        )
        """,
        "CREATE INDEX idx_competitor_alias_key ON competitor_alias(alias_key)",
        """
        CREATE TABLE investigation_competitor (
            id              INTEGER PRIMARY KEY,
            investigation_id INTEGER NOT NULL REFERENCES investigation(id) ON DELETE CASCADE,
            competitor_id   INTEGER NOT NULL REFERENCES competitor(id) ON DELETE RESTRICT,
            classification  TEXT NOT NULL CHECK (classification IN (
                'direct', 'indirect', 'substitute', 'adjacent', 'current_alternative'
            )),
            review_status   TEXT NOT NULL DEFAULT 'candidate' CHECK (review_status IN (
                'candidate', 'needs_review', 'confirmed', 'rejected'
            )),
            confidence      REAL NOT NULL DEFAULT 0.35 CHECK (confidence >= 0 AND confidence <= 1),
            rationale       TEXT NOT NULL DEFAULT '',
            created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            updated_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            UNIQUE (investigation_id, competitor_id),
            UNIQUE (id, investigation_id)
        )
        """,
        "CREATE INDEX idx_investigation_competitor_status ON investigation_competitor(investigation_id, review_status)",
        """
        CREATE TABLE competitor_link_evidence (
            relation_id     INTEGER NOT NULL,
            investigation_id INTEGER NOT NULL,
            evidence_id     INTEGER NOT NULL,
            relation        TEXT NOT NULL CHECK (relation IN ('supports', 'contradicts', 'context')),
            rationale       TEXT NOT NULL DEFAULT '',
            created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            PRIMARY KEY (relation_id, evidence_id, relation),
            FOREIGN KEY (relation_id, investigation_id)
                REFERENCES investigation_competitor(id, investigation_id) ON DELETE CASCADE,
            FOREIGN KEY (evidence_id, investigation_id)
                REFERENCES evidence(id, investigation_id) ON DELETE CASCADE
        )
        """,
        "CREATE INDEX idx_competitor_link_evidence_evidence ON competitor_link_evidence(evidence_id)",
        """
        CREATE TABLE competitor_fact (
            id              INTEGER PRIMARY KEY,
            investigation_id INTEGER NOT NULL,
            competitor_id   INTEGER NOT NULL,
            attribute       TEXT NOT NULL CHECK (attribute IN (
                'target_audience', 'value_proposition', 'feature', 'integration',
                'pricing_model', 'pricing', 'positioning', 'distribution', 'security',
                'deployment', 'support', 'limitation', 'other'
            )),
            value           TEXT NOT NULL CHECK (length(trim(value)) > 0),
            amount          REAL CHECK (amount IS NULL OR amount >= 0),
            currency        TEXT,
            billing_period  TEXT,
            review_status   TEXT NOT NULL DEFAULT 'candidate' CHECK (review_status IN (
                'candidate', 'needs_review', 'verified', 'rejected'
            )),
            confidence      REAL NOT NULL DEFAULT 0.5 CHECK (confidence >= 0 AND confidence <= 1),
            notes           TEXT NOT NULL DEFAULT '',
            created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            updated_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            UNIQUE (id, investigation_id),
            FOREIGN KEY (investigation_id, competitor_id)
                REFERENCES investigation_competitor(investigation_id, competitor_id) ON DELETE CASCADE,
            CHECK ((amount IS NULL AND currency IS NULL) OR
                   (amount IS NOT NULL AND currency IS NOT NULL AND length(currency) = 3))
        )
        """,
        "CREATE INDEX idx_competitor_fact_lookup ON competitor_fact(investigation_id, competitor_id, attribute, review_status)",
        """
        CREATE TABLE competitor_fact_evidence (
            fact_id          INTEGER NOT NULL,
            investigation_id INTEGER NOT NULL,
            evidence_id      INTEGER NOT NULL,
            relation         TEXT NOT NULL CHECK (relation IN ('supports', 'contradicts', 'context')),
            rationale        TEXT NOT NULL DEFAULT '',
            created_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            PRIMARY KEY (fact_id, evidence_id, relation),
            FOREIGN KEY (fact_id, investigation_id)
                REFERENCES competitor_fact(id, investigation_id) ON DELETE CASCADE,
            FOREIGN KEY (evidence_id, investigation_id)
                REFERENCES evidence(id, investigation_id) ON DELETE CASCADE
        )
        """,
        "CREATE INDEX idx_competitor_fact_evidence_evidence ON competitor_fact_evidence(evidence_id)",
    ],
    # v11: cooldowns persistentes para respeitar rate limits e backoff dos provedores.
    [
        """
        CREATE TABLE provider_cooldown (
            provider      TEXT PRIMARY KEY,
            blocked_until TEXT NOT NULL,
            reason        TEXT NOT NULL DEFAULT '',
            updated_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
        )
        """,
        "CREATE INDEX idx_provider_cooldown_until ON provider_cooldown(blocked_until)",
    ],
    # v12: natureza do conteúdo, histórico de revisão e integridade da cadeia de evidências.
    [
        """
        ALTER TABLE evidence ADD COLUMN content_kind TEXT NOT NULL DEFAULT 'unknown'
        CHECK (content_kind IN (
            'unknown', 'technical_implementation_question', 'project_requirement',
            'project_or_idea_description', 'promotional_content'
        ))
        """,
        """
        CREATE TABLE evidence_review_event (
            id                INTEGER PRIMARY KEY,
            evidence_id       INTEGER NOT NULL,
            investigation_id  INTEGER NOT NULL,
            previous_status   TEXT NOT NULL CHECK (previous_status IN (
                'candidate', 'needs_review', 'accepted', 'rejected'
            )),
            new_status        TEXT NOT NULL CHECK (new_status IN (
                'candidate', 'needs_review', 'accepted', 'rejected'
            )),
            reason            TEXT NOT NULL DEFAULT '',
            reviewer          TEXT NOT NULL DEFAULT 'local_user',
            created_at        TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            FOREIGN KEY (evidence_id, investigation_id)
                REFERENCES evidence(id, investigation_id) ON DELETE CASCADE
        )
        """,
        "CREATE INDEX idx_evidence_review_event_evidence ON evidence_review_event(evidence_id, id)",
        """
        CREATE TRIGGER trg_claim_evidence_requires_accepted
        BEFORE INSERT ON claim_evidence
        WHEN NEW.relation IN ('supports', 'contradicts')
             AND COALESCE((
                 SELECT review_status FROM evidence
                 WHERE id=NEW.evidence_id AND investigation_id=NEW.investigation_id
             ), '') <> 'accepted'
        BEGIN
            SELECT RAISE(ABORT, 'supporting or contradicting evidence must be accepted');
        END
        """,
        """
        CREATE TRIGGER trg_claim_evidence_rejects_rejected
        BEFORE INSERT ON claim_evidence
        WHEN COALESCE((
            SELECT review_status FROM evidence
            WHERE id=NEW.evidence_id AND investigation_id=NEW.investigation_id
        ), '') = 'rejected'
        BEGIN
            SELECT RAISE(ABORT, 'rejected evidence cannot be linked to a claim');
        END
        """,
        """
        CREATE TRIGGER trg_claim_evidence_requires_accepted_update
        BEFORE UPDATE OF evidence_id, investigation_id, relation ON claim_evidence
        WHEN NEW.relation IN ('supports', 'contradicts')
             AND COALESCE((
                 SELECT review_status FROM evidence
                 WHERE id=NEW.evidence_id AND investigation_id=NEW.investigation_id
             ), '') <> 'accepted'
        BEGIN
            SELECT RAISE(ABORT, 'supporting or contradicting evidence must be accepted');
        END
        """,
        """
        CREATE TRIGGER trg_claim_evidence_rejects_rejected_update
        BEFORE UPDATE OF evidence_id, investigation_id, relation ON claim_evidence
        WHEN COALESCE((
            SELECT review_status FROM evidence
            WHERE id=NEW.evidence_id AND investigation_id=NEW.investigation_id
        ), '') = 'rejected'
        BEGIN
            SELECT RAISE(ABORT, 'rejected evidence cannot be linked to a claim');
        END
        """,
        """
        CREATE TRIGGER trg_evidence_review_invalidates_claims
        AFTER UPDATE OF review_status ON evidence
        WHEN OLD.review_status='accepted' AND NEW.review_status <> 'accepted'
        BEGIN
            UPDATE claim
               SET status='needs_review',
                   updated_at=strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
             WHERE id IN (
                 SELECT claim_id FROM claim_evidence
                  WHERE evidence_id=NEW.id AND relation IN ('supports', 'contradicts')
             );
            UPDATE conclusion
               SET status='needs_review',
                   updated_at=strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
             WHERE status <> 'rejected'
               AND id IN (
                   SELECT cc.conclusion_id
                     FROM conclusion_claim cc
                     JOIN claim_evidence ce ON ce.claim_id=cc.claim_id
                    WHERE ce.evidence_id=NEW.id
                      AND ce.relation IN ('supports', 'contradicts')
               );
        END
        """,
        # Relações antigas permanecem auditáveis, mas alegações/conclusões que
        # dependiam de evidência não aceita voltam para revisão humana.
        """
        UPDATE claim
           SET status='needs_review',
               updated_at=strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
         WHERE id IN (
             SELECT ce.claim_id FROM claim_evidence ce
             JOIN evidence e ON e.id=ce.evidence_id
             WHERE ce.relation IN ('supports', 'contradicts')
               AND e.review_status <> 'accepted'
         )
        """,
        """
        UPDATE conclusion
           SET status='needs_review',
               updated_at=strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
         WHERE status <> 'rejected'
           AND id IN (
               SELECT cc.conclusion_id
                 FROM conclusion_claim cc
                 JOIN claim_evidence ce ON ce.claim_id=cc.claim_id
                 JOIN evidence e ON e.id=ce.evidence_id
                WHERE ce.relation IN ('supports', 'contradicts')
                  AND e.review_status <> 'accepted'
           )
        """,
    ],
    # v13: escopo contextual da evidência, separado da natureza do documento.
    [
        """ALTER TABLE evidence ADD COLUMN context_scope TEXT NOT NULL DEFAULT 'unknown'
           CHECK (context_scope IN (
               'unknown', 'software_implementation', 'business_workflow', 'project_process'
           ))""",
        """ALTER TABLE evidence ADD COLUMN classification_current INTEGER NOT NULL DEFAULT 1
           CHECK (classification_current IN (0, 1))""",
        "CREATE INDEX idx_evidence_context_scope ON evidence(investigation_id, context_scope)",
        "CREATE INDEX idx_evidence_classifier_current ON evidence(investigation_id, classifier_name, classification_current)",
    ],
    # v14: clusters de problemas ligados a claims; evidências continuam em claim_evidence.
    [
        """
        CREATE TABLE problem_cluster (
            id                       INTEGER PRIMARY KEY,
            investigation_id         INTEGER NOT NULL REFERENCES investigation(id) ON DELETE CASCADE,
            claim_id                 INTEGER NOT NULL,
            cluster_key              TEXT NOT NULL CHECK (length(trim(cluster_key)) > 0),
            label                    TEXT NOT NULL CHECK (length(trim(label)) > 0),
            theme                    TEXT NOT NULL DEFAULT '',
            context_scope            TEXT NOT NULL DEFAULT 'unknown' CHECK (context_scope IN (
                'unknown', 'software_implementation', 'business_workflow', 'project_process'
            )),
            target_segment_hypothesis TEXT NOT NULL DEFAULT '',
            grouping_method          TEXT NOT NULL DEFAULT 'manual' CHECK (
                grouping_method IN ('manual', 'lexical_suggestion')
            ),
            review_status            TEXT NOT NULL DEFAULT 'candidate' CHECK (
                review_status IN ('candidate', 'needs_review', 'accepted', 'rejected')
            ),
            notes                    TEXT NOT NULL DEFAULT '',
            created_at               TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            updated_at               TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            UNIQUE (investigation_id, cluster_key),
            UNIQUE (claim_id),
            UNIQUE (id, investigation_id),
            FOREIGN KEY (claim_id, investigation_id)
                REFERENCES claim(id, investigation_id) ON DELETE CASCADE
        )
        """,
        "CREATE INDEX idx_problem_cluster_lookup ON problem_cluster(investigation_id, review_status, context_scope)",
        """
        CREATE TABLE problem_cluster_review_event (
            id                INTEGER PRIMARY KEY,
            cluster_id        INTEGER NOT NULL,
            investigation_id  INTEGER NOT NULL,
            previous_status   TEXT NOT NULL CHECK (previous_status IN (
                'candidate', 'needs_review', 'accepted', 'rejected'
            )),
            new_status        TEXT NOT NULL CHECK (new_status IN (
                'candidate', 'needs_review', 'accepted', 'rejected'
            )),
            reason            TEXT NOT NULL DEFAULT '',
            reviewer          TEXT NOT NULL DEFAULT 'local_user',
            created_at        TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            FOREIGN KEY (cluster_id, investigation_id)
                REFERENCES problem_cluster(id, investigation_id) ON DELETE CASCADE
        )
        """,
        "CREATE INDEX idx_problem_cluster_event_lookup ON problem_cluster_review_event(cluster_id, investigation_id, id)",
        """
        CREATE TRIGGER trg_problem_cluster_accept_requires_support_insert
        BEFORE INSERT ON problem_cluster
        WHEN NEW.review_status='accepted' AND NOT EXISTS (
            SELECT 1 FROM claim_evidence ce JOIN evidence e
              ON e.id=ce.evidence_id AND e.investigation_id=ce.investigation_id
            WHERE ce.claim_id=NEW.claim_id AND ce.investigation_id=NEW.investigation_id
              AND ce.relation='supports' AND e.review_status='accepted'
        )
        BEGIN
            SELECT RAISE(ABORT, 'accepted problem cluster requires accepted supporting evidence');
        END
        """,
        """
        CREATE TRIGGER trg_problem_cluster_accept_requires_support_update
        BEFORE UPDATE OF review_status, claim_id, investigation_id ON problem_cluster
        WHEN NEW.review_status='accepted' AND NOT EXISTS (
            SELECT 1 FROM claim_evidence ce JOIN evidence e
              ON e.id=ce.evidence_id AND e.investigation_id=ce.investigation_id
            WHERE ce.claim_id=NEW.claim_id AND ce.investigation_id=NEW.investigation_id
              AND ce.relation='supports' AND e.review_status='accepted'
        )
        BEGIN
            SELECT RAISE(ABORT, 'accepted problem cluster requires accepted supporting evidence');
        END
        """,
        """
        CREATE TRIGGER trg_evidence_review_reopens_problem_cluster
        AFTER UPDATE OF review_status ON evidence
        WHEN OLD.review_status='accepted' AND NEW.review_status <> 'accepted'
        BEGIN
            INSERT INTO problem_cluster_review_event
                (cluster_id, investigation_id, previous_status, new_status, reason, reviewer)
            SELECT pc.id, pc.investigation_id, 'accepted', 'needs_review',
                   'Evidência de suporte deixou de estar accepted.', 'system'
              FROM problem_cluster pc
              JOIN claim_evidence ce ON ce.claim_id=pc.claim_id
             WHERE pc.review_status='accepted' AND ce.evidence_id=NEW.id
               AND ce.investigation_id=NEW.investigation_id AND ce.relation='supports'
               AND NOT EXISTS (
                   SELECT 1 FROM claim_evidence ce2 JOIN evidence e2
                     ON e2.id=ce2.evidence_id AND e2.investigation_id=ce2.investigation_id
                    WHERE ce2.claim_id=pc.claim_id AND ce2.investigation_id=pc.investigation_id
                      AND ce2.relation='supports' AND e2.review_status='accepted'
               );
            UPDATE problem_cluster
               SET review_status='needs_review',
                   updated_at=strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
             WHERE review_status='accepted'
               AND id IN (
                   SELECT pc.id FROM problem_cluster pc
                   JOIN claim_evidence ce ON ce.claim_id=pc.claim_id
                  WHERE ce.evidence_id=NEW.id AND ce.investigation_id=NEW.investigation_id
                    AND ce.relation='supports'
                    AND NOT EXISTS (
                        SELECT 1 FROM claim_evidence ce2 JOIN evidence e2
                          ON e2.id=ce2.evidence_id AND e2.investigation_id=ce2.investigation_id
                         WHERE ce2.claim_id=pc.claim_id AND ce2.investigation_id=pc.investigation_id
                           AND ce2.relation='supports' AND e2.review_status='accepted'
                    )
               );
        END
        """,
        """
        CREATE TRIGGER trg_claim_evidence_delete_reopens_problem_cluster
        AFTER DELETE ON claim_evidence
        WHEN OLD.relation='supports'
        BEGIN
            INSERT INTO problem_cluster_review_event
                (cluster_id, investigation_id, previous_status, new_status, reason, reviewer)
            SELECT pc.id, pc.investigation_id, 'accepted', 'needs_review',
                   'Relação de suporte foi removida e não restaram outros suportes accepted.', 'system'
              FROM problem_cluster pc
             WHERE pc.claim_id=OLD.claim_id AND pc.investigation_id=OLD.investigation_id
               AND pc.review_status='accepted'
               AND NOT EXISTS (
                   SELECT 1 FROM claim_evidence ce JOIN evidence e
                     ON e.id=ce.evidence_id AND e.investigation_id=ce.investigation_id
                    WHERE ce.claim_id=pc.claim_id AND ce.investigation_id=pc.investigation_id
                      AND ce.relation='supports' AND e.review_status='accepted'
               );
            UPDATE problem_cluster
               SET review_status='needs_review',
                   updated_at=strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
             WHERE claim_id=OLD.claim_id AND investigation_id=OLD.investigation_id
               AND review_status='accepted'
               AND NOT EXISTS (
                   SELECT 1 FROM claim_evidence ce JOIN evidence e
                     ON e.id=ce.evidence_id AND e.investigation_id=ce.investigation_id
                    WHERE ce.claim_id=OLD.claim_id AND ce.investigation_id=OLD.investigation_id
                      AND ce.relation='supports' AND e.review_status='accepted'
               );
        END
        """,
        """
        CREATE TRIGGER trg_claim_evidence_update_reopens_problem_cluster
        AFTER UPDATE OF claim_id, evidence_id, investigation_id, relation ON claim_evidence
        WHEN OLD.relation='supports'
        BEGIN
            INSERT INTO problem_cluster_review_event
                (cluster_id, investigation_id, previous_status, new_status, reason, reviewer)
            SELECT pc.id, pc.investigation_id, 'accepted', 'needs_review',
                   'Relação de suporte foi alterada e não restaram outros suportes accepted.', 'system'
              FROM problem_cluster pc
             WHERE pc.claim_id=OLD.claim_id AND pc.investigation_id=OLD.investigation_id
               AND pc.review_status='accepted'
               AND NOT EXISTS (
                   SELECT 1 FROM claim_evidence ce JOIN evidence e
                     ON e.id=ce.evidence_id AND e.investigation_id=ce.investigation_id
                    WHERE ce.claim_id=pc.claim_id AND ce.investigation_id=pc.investigation_id
                      AND ce.relation='supports' AND e.review_status='accepted'
               );
            UPDATE problem_cluster
               SET review_status='needs_review',
                   updated_at=strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
             WHERE claim_id=OLD.claim_id AND investigation_id=OLD.investigation_id
               AND review_status='accepted'
               AND NOT EXISTS (
                   SELECT 1 FROM claim_evidence ce JOIN evidence e
                     ON e.id=ce.evidence_id AND e.investigation_id=ce.investigation_id
                    WHERE ce.claim_id=OLD.claim_id AND ce.investigation_id=OLD.investigation_id
                      AND ce.relation='supports' AND e.review_status='accepted'
               );
        END
        """,
    ],
    # v15: oportunidades estruturadas ligadas a conclusões, clusters e claims existentes.
    [
        """
        CREATE TABLE opportunity (
            id                               INTEGER PRIMARY KEY,
            investigation_id                 INTEGER NOT NULL REFERENCES investigation(id) ON DELETE CASCADE,
            conclusion_id                    INTEGER NOT NULL UNIQUE,
            title                            TEXT NOT NULL CHECK (length(trim(title)) > 0),
            buyer_hypothesis                 TEXT NOT NULL DEFAULT '',
            user_hypothesis                  TEXT NOT NULL DEFAULT '',
            workflow_context_hypothesis      TEXT NOT NULL DEFAULT '',
            current_alternatives_hypothesis  TEXT NOT NULL DEFAULT '',
            solution_hypothesis              TEXT NOT NULL DEFAULT '',
            value_proposition_hypothesis     TEXT NOT NULL DEFAULT '',
            monetization_hypothesis          TEXT NOT NULL DEFAULT '',
            geography_hypothesis             TEXT NOT NULL DEFAULT '',
            key_assumptions                  TEXT NOT NULL DEFAULT '',
            open_questions                   TEXT NOT NULL DEFAULT '',
            constraints                      TEXT NOT NULL DEFAULT '',
            notes                            TEXT NOT NULL DEFAULT '',
            status                           TEXT NOT NULL DEFAULT 'draft' CHECK (
                status IN ('draft', 'needs_research', 'ready_for_validation', 'rejected', 'archived')
            ),
            created_at                       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            updated_at                       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            UNIQUE (id, investigation_id),
            FOREIGN KEY (conclusion_id, investigation_id)
                REFERENCES conclusion(id, investigation_id) ON DELETE CASCADE
        )
        """,
        "CREATE INDEX idx_opportunity_lookup ON opportunity(investigation_id, status, id)",
        """
        CREATE TABLE opportunity_cluster (
            opportunity_id  INTEGER NOT NULL,
            cluster_id      INTEGER NOT NULL,
            investigation_id INTEGER NOT NULL,
            relation        TEXT NOT NULL CHECK (relation IN (
                'primary_problem', 'related_problem', 'adjacent_problem'
            )),
            rationale       TEXT NOT NULL DEFAULT '',
            created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            PRIMARY KEY (opportunity_id, cluster_id),
            FOREIGN KEY (opportunity_id, investigation_id)
                REFERENCES opportunity(id, investigation_id) ON DELETE CASCADE,
            FOREIGN KEY (cluster_id, investigation_id)
                REFERENCES problem_cluster(id, investigation_id) ON DELETE CASCADE
        )
        """,
        "CREATE UNIQUE INDEX idx_opportunity_single_primary_cluster ON opportunity_cluster(opportunity_id) WHERE relation='primary_problem'",
        "CREATE INDEX idx_opportunity_cluster_lookup ON opportunity_cluster(cluster_id, investigation_id)",
        """
        CREATE TABLE opportunity_event (
            id                INTEGER PRIMARY KEY,
            opportunity_id    INTEGER NOT NULL,
            investigation_id  INTEGER NOT NULL,
            event_type        TEXT NOT NULL CHECK (event_type IN (
                'created', 'updated', 'status_changed', 'cluster_added'
            )),
            previous_status   TEXT,
            new_status        TEXT,
            changed_fields_json TEXT NOT NULL DEFAULT '[]',
            snapshot_json     TEXT NOT NULL,
            reason            TEXT NOT NULL DEFAULT '',
            actor             TEXT NOT NULL DEFAULT 'local_user',
            created_at        TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            FOREIGN KEY (opportunity_id, investigation_id)
                REFERENCES opportunity(id, investigation_id) ON DELETE CASCADE
        )
        """,
        "CREATE INDEX idx_opportunity_event_lookup ON opportunity_event(opportunity_id, investigation_id, id)",
        """
        CREATE TRIGGER trg_opportunity_ready_requires_details_insert
        BEFORE INSERT ON opportunity
        WHEN NEW.status='ready_for_validation' AND (
            length(trim(NEW.buyer_hypothesis))=0 OR
            length(trim(NEW.current_alternatives_hypothesis))=0 OR
            length(trim(NEW.solution_hypothesis))=0 OR
            length(trim(NEW.value_proposition_hypothesis))=0 OR
            length(trim(NEW.key_assumptions))=0 OR
            length(trim(NEW.open_questions))=0
        )
        BEGIN
            SELECT RAISE(ABORT, 'ready_for_validation requires buyer, alternatives, solution, value proposition, assumptions and open questions');
        END
        """,
        """
        CREATE TRIGGER trg_opportunity_ready_requires_details_update
        BEFORE UPDATE OF status, buyer_hypothesis, current_alternatives_hypothesis,
                         solution_hypothesis, value_proposition_hypothesis,
                         key_assumptions, open_questions ON opportunity
        WHEN NEW.status='ready_for_validation' AND (
            length(trim(NEW.buyer_hypothesis))=0 OR
            length(trim(NEW.current_alternatives_hypothesis))=0 OR
            length(trim(NEW.solution_hypothesis))=0 OR
            length(trim(NEW.value_proposition_hypothesis))=0 OR
            length(trim(NEW.key_assumptions))=0 OR
            length(trim(NEW.open_questions))=0
        )
        BEGIN
            SELECT RAISE(ABORT, 'ready_for_validation requires buyer, alternatives, solution, value proposition, assumptions and open questions');
        END
        """,
    ],
    # v16: lacunas competitivas delimitadas e revisão adversarial rastreável.
    [
        """
        CREATE TABLE opportunity_competitor_gap (
            id                 INTEGER PRIMARY KEY,
            investigation_id   INTEGER NOT NULL,
            opportunity_id     INTEGER NOT NULL,
            competitor_id      INTEGER NOT NULL,
            competitor_fact_id INTEGER,
            gap_type            TEXT NOT NULL CHECK (gap_type IN (
                'documented_limitation', 'unmet_need', 'coverage_unknown'
            )),
            scope               TEXT NOT NULL CHECK (length(trim(scope)) > 0),
            statement           TEXT NOT NULL CHECK (length(trim(statement)) > 0),
            rationale           TEXT NOT NULL DEFAULT '',
            review_status       TEXT NOT NULL DEFAULT 'candidate' CHECK (review_status IN (
                'candidate', 'needs_review', 'accepted', 'reviewed_unknown', 'rejected'
            )),
            review_reason       TEXT NOT NULL DEFAULT '',
            reviewer            TEXT NOT NULL DEFAULT 'local_user',
            created_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            updated_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            UNIQUE (id, investigation_id),
            FOREIGN KEY (opportunity_id, investigation_id)
                REFERENCES opportunity(id, investigation_id) ON DELETE CASCADE,
            FOREIGN KEY (investigation_id, competitor_id)
                REFERENCES investigation_competitor(investigation_id, competitor_id) ON DELETE RESTRICT,
            FOREIGN KEY (competitor_fact_id, investigation_id)
                REFERENCES competitor_fact(id, investigation_id) ON DELETE RESTRICT,
            CHECK (
                (gap_type='documented_limitation' AND competitor_fact_id IS NOT NULL) OR
                (gap_type IN ('unmet_need', 'coverage_unknown') AND competitor_fact_id IS NULL)
            ),
            CHECK (review_status <> 'reviewed_unknown' OR gap_type='coverage_unknown'),
            CHECK (gap_type <> 'coverage_unknown' OR review_status <> 'accepted')
        )
        """,
        "CREATE INDEX idx_opportunity_competitor_gap_lookup ON opportunity_competitor_gap(investigation_id, opportunity_id, competitor_id, review_status)",
        """
        CREATE TABLE opportunity_gap_evidence (
            gap_id           INTEGER NOT NULL,
            investigation_id INTEGER NOT NULL,
            evidence_id      INTEGER NOT NULL,
            relation         TEXT NOT NULL CHECK (relation IN ('supports', 'contradicts', 'context')),
            rationale        TEXT NOT NULL DEFAULT '',
            created_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            PRIMARY KEY (gap_id, evidence_id, relation),
            FOREIGN KEY (gap_id, investigation_id)
                REFERENCES opportunity_competitor_gap(id, investigation_id) ON DELETE CASCADE,
            FOREIGN KEY (evidence_id, investigation_id)
                REFERENCES evidence(id, investigation_id) ON DELETE CASCADE
        )
        """,
        "CREATE INDEX idx_opportunity_gap_evidence_evidence ON opportunity_gap_evidence(evidence_id)",
        """
        CREATE TABLE opportunity_competitor_gap_event (
            id                INTEGER PRIMARY KEY,
            gap_id            INTEGER NOT NULL,
            investigation_id  INTEGER NOT NULL,
            event_type        TEXT NOT NULL CHECK (event_type IN ('created', 'evidence_added', 'reviewed', 'updated')),
            previous_status   TEXT,
            new_status        TEXT,
            snapshot_json     TEXT NOT NULL,
            reason            TEXT NOT NULL DEFAULT '',
            actor             TEXT NOT NULL DEFAULT 'local_user',
            created_at        TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            FOREIGN KEY (gap_id, investigation_id)
                REFERENCES opportunity_competitor_gap(id, investigation_id) ON DELETE CASCADE
        )
        """,
        "CREATE INDEX idx_opportunity_gap_event_lookup ON opportunity_competitor_gap_event(gap_id, investigation_id, id)",
        """
        CREATE TABLE opportunity_adversarial_review (
            id                       INTEGER PRIMARY KEY,
            investigation_id         INTEGER NOT NULL,
            opportunity_id           INTEGER NOT NULL,
            alternative_explanations TEXT NOT NULL DEFAULT '',
            counterevidence_sought   TEXT NOT NULL DEFAULT '',
            risks                    TEXT NOT NULL DEFAULT '',
            dependencies             TEXT NOT NULL DEFAULT '',
            abandonment_conditions   TEXT NOT NULL DEFAULT '',
            review_status            TEXT NOT NULL DEFAULT 'draft' CHECK (review_status IN (
                'draft', 'needs_review', 'reviewed'
            )),
            review_reason            TEXT NOT NULL DEFAULT '',
            reviewer                 TEXT NOT NULL DEFAULT 'local_user',
            created_at               TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            updated_at               TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            UNIQUE (opportunity_id, investigation_id),
            FOREIGN KEY (opportunity_id, investigation_id)
                REFERENCES opportunity(id, investigation_id) ON DELETE CASCADE
        )
        """,
        """
        CREATE TABLE opportunity_adversarial_event (
            id               INTEGER PRIMARY KEY,
            review_id        INTEGER NOT NULL REFERENCES opportunity_adversarial_review(id) ON DELETE CASCADE,
            event_type       TEXT NOT NULL CHECK (event_type IN ('created', 'updated', 'reviewed')),
            previous_status  TEXT,
            new_status       TEXT,
            changed_fields_json TEXT NOT NULL DEFAULT '[]',
            snapshot_json    TEXT NOT NULL,
            reason           TEXT NOT NULL DEFAULT '',
            actor            TEXT NOT NULL DEFAULT 'local_user',
            created_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
        )
        """,
        "CREATE INDEX idx_opportunity_adversarial_event_lookup ON opportunity_adversarial_event(review_id, id)",
        """
        CREATE TRIGGER trg_gap_validate_before_insert
        BEFORE INSERT ON opportunity_competitor_gap
        BEGIN
            SELECT RAISE(ABORT, 'documented_limitation requires a verified limitation fact for the same competitor')
            WHERE NEW.gap_type='documented_limitation' AND NOT EXISTS (
                SELECT 1 FROM competitor_fact cf
                 WHERE cf.id=NEW.competitor_fact_id
                   AND cf.investigation_id=NEW.investigation_id
                   AND cf.competitor_id=NEW.competitor_id
                   AND cf.attribute='limitation' AND cf.review_status='verified'
                   AND EXISTS (
                       SELECT 1 FROM competitor_fact_evidence cfe
                       JOIN evidence e ON e.id=cfe.evidence_id AND e.investigation_id=cfe.investigation_id
                        WHERE cfe.fact_id=cf.id AND cfe.investigation_id=cf.investigation_id
                          AND cfe.relation='supports' AND e.review_status='accepted'
                   )
            );
            SELECT RAISE(ABORT, 'accepted gap requires a confirmed competitor and a review reason')
            WHERE NEW.review_status IN ('accepted', 'reviewed_unknown') AND (
                NOT EXISTS (
                    SELECT 1 FROM investigation_competitor ic
                     WHERE ic.investigation_id=NEW.investigation_id
                       AND ic.competitor_id=NEW.competitor_id AND ic.review_status='confirmed'
                ) OR length(trim(NEW.review_reason))=0
            );
            SELECT RAISE(ABORT, 'accepted documented limitation requires verified limitation fact')
            WHERE NEW.review_status='accepted' AND NEW.gap_type='documented_limitation' AND NOT EXISTS (
                SELECT 1 FROM competitor_fact cf
                 WHERE cf.id=NEW.competitor_fact_id
                   AND cf.investigation_id=NEW.investigation_id
                   AND cf.competitor_id=NEW.competitor_id
                   AND cf.attribute='limitation' AND cf.review_status='verified'
                   AND EXISTS (
                       SELECT 1 FROM competitor_fact_evidence cfe
                       JOIN evidence e ON e.id=cfe.evidence_id AND e.investigation_id=cfe.investigation_id
                        WHERE cfe.fact_id=cf.id AND cfe.investigation_id=cf.investigation_id
                          AND cfe.relation='supports' AND e.review_status='accepted'
                   )
            );
            SELECT RAISE(ABORT, 'accepted unmet need requires accepted support in an opportunity problem cluster')
            WHERE NEW.review_status='accepted' AND NEW.gap_type='unmet_need' AND NOT EXISTS (
                SELECT 1 FROM opportunity_cluster oc
                JOIN problem_cluster pc
                  ON pc.id=oc.cluster_id AND pc.investigation_id=oc.investigation_id
                JOIN claim_evidence ce
                  ON ce.claim_id=pc.claim_id AND ce.investigation_id=pc.investigation_id
                JOIN evidence e
                  ON e.id=ce.evidence_id AND e.investigation_id=ce.investigation_id
                 WHERE oc.opportunity_id=NEW.opportunity_id
                   AND oc.investigation_id=NEW.investigation_id
                   AND ce.relation='supports' AND e.review_status='accepted'
            );
            SELECT RAISE(ABORT, 'coverage_unknown can only be marked reviewed_unknown, not accepted')
            WHERE NEW.gap_type='coverage_unknown' AND NEW.review_status='accepted';
        END
        """,
        """
        CREATE TRIGGER trg_gap_validate_before_update
        BEFORE UPDATE OF gap_type, competitor_id, competitor_fact_id, review_status, review_reason
        ON opportunity_competitor_gap
        BEGIN
            SELECT RAISE(ABORT, 'documented_limitation requires a verified limitation fact for the same competitor')
            WHERE NEW.review_status='accepted' AND NEW.gap_type='documented_limitation' AND NOT EXISTS (
                SELECT 1 FROM competitor_fact cf
                 WHERE cf.id=NEW.competitor_fact_id
                   AND cf.investigation_id=NEW.investigation_id
                   AND cf.competitor_id=NEW.competitor_id
                   AND cf.attribute='limitation' AND cf.review_status='verified'
                   AND EXISTS (
                       SELECT 1 FROM competitor_fact_evidence cfe
                       JOIN evidence e ON e.id=cfe.evidence_id AND e.investigation_id=cfe.investigation_id
                        WHERE cfe.fact_id=cf.id AND cfe.investigation_id=cf.investigation_id
                          AND cfe.relation='supports' AND e.review_status='accepted'
                   )
            );
            SELECT RAISE(ABORT, 'accepted gap requires a confirmed competitor and a review reason')
            WHERE NEW.review_status IN ('accepted', 'reviewed_unknown') AND (
                NOT EXISTS (
                    SELECT 1 FROM investigation_competitor ic
                     WHERE ic.investigation_id=NEW.investigation_id
                       AND ic.competitor_id=NEW.competitor_id AND ic.review_status='confirmed'
                ) OR length(trim(NEW.review_reason))=0
            );
            SELECT RAISE(ABORT, 'accepted documented limitation requires verified limitation fact')
            WHERE NEW.review_status='accepted' AND NEW.gap_type='documented_limitation' AND NOT EXISTS (
                SELECT 1 FROM competitor_fact cf
                 WHERE cf.id=NEW.competitor_fact_id
                   AND cf.investigation_id=NEW.investigation_id
                   AND cf.competitor_id=NEW.competitor_id
                   AND cf.attribute='limitation' AND cf.review_status='verified'
                   AND EXISTS (
                       SELECT 1 FROM competitor_fact_evidence cfe
                       JOIN evidence e ON e.id=cfe.evidence_id AND e.investigation_id=cfe.investigation_id
                        WHERE cfe.fact_id=cf.id AND cfe.investigation_id=cf.investigation_id
                          AND cfe.relation='supports' AND e.review_status='accepted'
                   )
            );
            SELECT RAISE(ABORT, 'accepted unmet need requires accepted support in an opportunity problem cluster')
            WHERE NEW.review_status='accepted' AND NEW.gap_type='unmet_need' AND NOT EXISTS (
                SELECT 1 FROM opportunity_cluster oc
                JOIN problem_cluster pc
                  ON pc.id=oc.cluster_id AND pc.investigation_id=oc.investigation_id
                JOIN claim_evidence ce
                  ON ce.claim_id=pc.claim_id AND ce.investigation_id=pc.investigation_id
                JOIN evidence e
                  ON e.id=ce.evidence_id AND e.investigation_id=ce.investigation_id
                 WHERE oc.opportunity_id=NEW.opportunity_id
                   AND oc.investigation_id=NEW.investigation_id
                   AND ce.relation='supports' AND e.review_status='accepted'
            );
            SELECT RAISE(ABORT, 'coverage_unknown can only be marked reviewed_unknown, not accepted')
            WHERE NEW.gap_type='coverage_unknown' AND NEW.review_status='accepted';
        END
        """,
        """
        CREATE TRIGGER trg_gap_evidence_requires_accepted_support
        BEFORE INSERT ON opportunity_gap_evidence
        WHEN NEW.relation IN ('supports', 'contradicts') AND NOT EXISTS (
            SELECT 1 FROM evidence e WHERE e.id=NEW.evidence_id
              AND e.investigation_id=NEW.investigation_id AND e.review_status='accepted'
        )
        BEGIN
            SELECT RAISE(ABORT, 'supports/contradicts requires accepted evidence');
        END
        """,
        """
        CREATE TRIGGER trg_gap_evidence_contradiction_reopens
        AFTER INSERT ON opportunity_gap_evidence
        WHEN NEW.relation='contradicts' AND EXISTS (
            SELECT 1 FROM evidence e WHERE e.id=NEW.evidence_id
              AND e.investigation_id=NEW.investigation_id AND e.review_status='accepted'
        )
        BEGIN
            UPDATE opportunity_competitor_gap
               SET review_status='needs_review',
                   review_reason='Contraevidência aceita adicionada; revisão necessária.',
                   updated_at=strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
             WHERE id=NEW.gap_id AND investigation_id=NEW.investigation_id
               AND review_status='accepted';
        END
        """,
        """
        CREATE TRIGGER trg_gap_evidence_delete_reopens
        AFTER DELETE ON opportunity_gap_evidence
        WHEN OLD.relation IN ('supports', 'contradicts')
        BEGIN
            UPDATE opportunity_competitor_gap
               SET review_status='needs_review',
                   review_reason='Relação de evidência removida; revisão necessária.',
                   updated_at=strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
             WHERE id=OLD.gap_id AND investigation_id=OLD.investigation_id
               AND review_status='accepted';
        END
        """,
        """
        CREATE TRIGGER trg_gap_fact_verification_downgrade
        AFTER UPDATE OF review_status, attribute, value ON competitor_fact
        WHEN OLD.review_status='verified' AND (
            NEW.review_status<>'verified' OR NEW.attribute<>'limitation' OR NEW.value<>OLD.value
        )
        BEGIN
            UPDATE opportunity_competitor_gap
               SET review_status='needs_review',
                   review_reason='Fato competitivo associado deixou de estar verificado ou foi alterado.',
                   updated_at=strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
             WHERE competitor_fact_id=OLD.id AND investigation_id=OLD.investigation_id
               AND review_status='accepted';
        END
        """,
        """
        CREATE TRIGGER trg_gap_competitor_confirmation_downgrade
        AFTER UPDATE OF review_status ON investigation_competitor
        WHEN OLD.review_status='confirmed' AND NEW.review_status<>'confirmed'
        BEGIN
            UPDATE opportunity_competitor_gap
               SET review_status='needs_review',
                   review_reason='A classificação do concorrente deixou de estar confirmada.',
                   updated_at=strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
             WHERE investigation_id=OLD.investigation_id AND competitor_id=OLD.competitor_id
               AND review_status IN ('accepted', 'reviewed_unknown');
        END
        """,
        """
        CREATE TRIGGER trg_gap_evidence_review_downgrade
        AFTER UPDATE OF review_status ON evidence
        WHEN OLD.review_status='accepted' AND NEW.review_status<>'accepted'
        BEGIN
            UPDATE investigation_competitor
               SET review_status='needs_review',
                   updated_at=strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
             WHERE review_status='confirmed' AND id IN (
                 SELECT cle.relation_id FROM competitor_link_evidence cle
                  WHERE cle.evidence_id=NEW.id AND cle.investigation_id=NEW.investigation_id
                    AND cle.relation='supports'
             )
               AND NOT EXISTS (
                   SELECT 1 FROM competitor_link_evidence cle
                   JOIN evidence e ON e.id=cle.evidence_id AND e.investigation_id=cle.investigation_id
                    WHERE cle.relation_id=investigation_competitor.id
                      AND cle.investigation_id=NEW.investigation_id
                      AND cle.relation='supports' AND e.review_status='accepted'
               );
            UPDATE competitor_fact
               SET review_status='needs_review',
                   updated_at=strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
             WHERE review_status='verified' AND id IN (
                 SELECT cfe.fact_id FROM competitor_fact_evidence cfe
                  WHERE cfe.evidence_id=NEW.id AND cfe.investigation_id=NEW.investigation_id
                    AND cfe.relation='supports'
             );
            UPDATE opportunity_competitor_gap
               SET review_status='needs_review',
                   review_reason='Evidência aceita anteriormente deixou de ser accepted.',
                   updated_at=strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
             WHERE investigation_id=NEW.investigation_id AND review_status IN ('accepted', 'reviewed_unknown')
               AND (
                   id IN (SELECT gap_id FROM opportunity_gap_evidence
                           WHERE evidence_id=NEW.id AND investigation_id=NEW.investigation_id)
                   OR competitor_fact_id IN (
                       SELECT cf.id FROM competitor_fact cf
                       JOIN competitor_fact_evidence cfe
                         ON cfe.fact_id=cf.id AND cfe.investigation_id=cf.investigation_id
                        WHERE cfe.evidence_id=NEW.id AND cfe.investigation_id=NEW.investigation_id
                          AND cfe.relation='supports'
                   )
                   OR EXISTS (
                       SELECT 1 FROM opportunity_competitor_gap g
                       JOIN opportunity_cluster oc
                         ON oc.opportunity_id=g.opportunity_id AND oc.investigation_id=g.investigation_id
                       JOIN problem_cluster pc
                         ON pc.id=oc.cluster_id AND pc.investigation_id=oc.investigation_id
                       JOIN claim_evidence ce
                         ON ce.claim_id=pc.claim_id AND ce.investigation_id=pc.investigation_id
                        WHERE g.id=opportunity_competitor_gap.id
                          AND g.investigation_id=opportunity_competitor_gap.investigation_id
                          AND ce.evidence_id=NEW.id AND ce.relation='supports'
                   )
               );
        END
        """,
        """
        CREATE TRIGGER trg_competitor_link_support_delete_reopens
        AFTER DELETE ON competitor_link_evidence
        WHEN OLD.relation='supports'
        BEGIN
            UPDATE investigation_competitor
               SET review_status='needs_review',
                   updated_at=strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
             WHERE id=OLD.relation_id AND investigation_id=OLD.investigation_id
               AND review_status='confirmed'
               AND NOT EXISTS (
                   SELECT 1 FROM competitor_link_evidence cle
                   JOIN evidence e ON e.id=cle.evidence_id AND e.investigation_id=cle.investigation_id
                    WHERE cle.relation_id=OLD.relation_id
                      AND cle.investigation_id=OLD.investigation_id
                      AND cle.relation='supports' AND e.review_status='accepted'
               );
        END
        """,
        """
        CREATE TRIGGER trg_competitor_fact_support_delete_reopens
        AFTER DELETE ON competitor_fact_evidence
        WHEN OLD.relation='supports'
        BEGIN
            UPDATE competitor_fact
               SET review_status='needs_review',
                   updated_at=strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
             WHERE id=OLD.fact_id AND investigation_id=OLD.investigation_id
               AND review_status='verified'
               AND NOT EXISTS (
                   SELECT 1 FROM competitor_fact_evidence cfe
                   JOIN evidence e ON e.id=cfe.evidence_id AND e.investigation_id=cfe.investigation_id
                    WHERE cfe.fact_id=OLD.fact_id
                      AND cfe.investigation_id=OLD.investigation_id
                      AND cfe.relation='supports' AND e.review_status='accepted'
               );
        END
        """,
        """
        CREATE TRIGGER trg_gap_claim_support_delete_reopens
        AFTER DELETE ON claim_evidence
        WHEN OLD.relation='supports'
        BEGIN
            UPDATE opportunity_competitor_gap
               SET review_status='needs_review',
                   review_reason='Suporte da claim foi removido; revisão de necessidade não atendida requerida.',
                   updated_at=strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
             WHERE review_status='accepted' AND gap_type='unmet_need'
               AND investigation_id=OLD.investigation_id
               AND EXISTS (
                   SELECT 1 FROM opportunity_cluster oc
                   JOIN problem_cluster pc
                     ON pc.id=oc.cluster_id AND pc.investigation_id=oc.investigation_id
                    WHERE oc.opportunity_id=opportunity_competitor_gap.opportunity_id
                      AND oc.investigation_id=opportunity_competitor_gap.investigation_id
                      AND pc.claim_id=OLD.claim_id
               )
               AND NOT EXISTS (
                   SELECT 1 FROM opportunity_cluster oc
                   JOIN problem_cluster pc
                     ON pc.id=oc.cluster_id AND pc.investigation_id=oc.investigation_id
                   JOIN claim_evidence ce
                     ON ce.claim_id=pc.claim_id AND ce.investigation_id=pc.investigation_id
                   JOIN evidence e
                     ON e.id=ce.evidence_id AND e.investigation_id=ce.investigation_id
                    WHERE oc.opportunity_id=opportunity_competitor_gap.opportunity_id
                      AND oc.investigation_id=opportunity_competitor_gap.investigation_id
                      AND ce.relation='supports' AND e.review_status='accepted'
               );
        END
        """,
        """
        CREATE TRIGGER trg_adversarial_review_requires_details_insert
        BEFORE INSERT ON opportunity_adversarial_review
        WHEN NEW.review_status='reviewed' AND (
            length(trim(NEW.alternative_explanations))=0 OR
            length(trim(NEW.counterevidence_sought))=0 OR
            length(trim(NEW.risks))=0 OR
            length(trim(NEW.dependencies))=0 OR
            length(trim(NEW.abandonment_conditions))=0 OR
            length(trim(NEW.review_reason))=0
        )
        BEGIN
            SELECT RAISE(ABORT, 'reviewed adversarial analysis requires all five fields and a reason');
        END
        """,
        """
        CREATE TRIGGER trg_adversarial_review_requires_details_update
        BEFORE UPDATE OF review_status, alternative_explanations, counterevidence_sought,
                         risks, dependencies, abandonment_conditions, review_reason
        ON opportunity_adversarial_review
        WHEN NEW.review_status='reviewed' AND (
            length(trim(NEW.alternative_explanations))=0 OR
            length(trim(NEW.counterevidence_sought))=0 OR
            length(trim(NEW.risks))=0 OR
            length(trim(NEW.dependencies))=0 OR
            length(trim(NEW.abandonment_conditions))=0 OR
            length(trim(NEW.review_reason))=0
        )
        BEGIN
            SELECT RAISE(ABORT, 'reviewed adversarial analysis requires all five fields and a reason');
        END
        """,
    ],
    # v17: páginas descobertas separadas da identidade global da empresa.
    [
        """
        CREATE TABLE competitor_page (
            id                  INTEGER PRIMARY KEY,
            investigation_id    INTEGER NOT NULL,
            opportunity_id      INTEGER NOT NULL,
            competitor_id       INTEGER NOT NULL,
            document_id         INTEGER NOT NULL REFERENCES search_document(id) ON DELETE CASCADE,
            page_type           TEXT NOT NULL CHECK (page_type IN (
                'product', 'feature', 'solution', 'pricing', 'documentation',
                'editorial', 'directory', 'homepage', 'unknown'
            )),
            business_flow       TEXT NOT NULL CHECK (business_flow IN (
                'accounts_payable', 'accounts_receivable', 'payment_reconciliation',
                'document_capture', 'general_finance', 'unknown'
            )),
            identity_candidate TEXT NOT NULL CHECK (length(trim(identity_candidate)) > 0),
            identity_basis     TEXT NOT NULL CHECK (identity_basis IN (
                'title_brand_segment', 'domain_label'
            )),
            page_label          TEXT NOT NULL DEFAULT '',
            relevance_score     INTEGER NOT NULL DEFAULT 0 CHECK (relevance_score >= 0),
            rationale           TEXT NOT NULL DEFAULT '',
            review_status       TEXT NOT NULL DEFAULT 'candidate' CHECK (review_status IN (
                'candidate', 'needs_review', 'accepted', 'rejected'
            )),
            created_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            updated_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            UNIQUE (investigation_id, opportunity_id, competitor_id, document_id),
            FOREIGN KEY (investigation_id, competitor_id)
                REFERENCES investigation_competitor(investigation_id, competitor_id) ON DELETE CASCADE,
            FOREIGN KEY (opportunity_id, investigation_id)
                REFERENCES opportunity(id, investigation_id) ON DELETE CASCADE
        )
        """,
        "CREATE INDEX idx_competitor_page_opportunity ON competitor_page(investigation_id, opportunity_id, business_flow, page_type)",
        "CREATE INDEX idx_competitor_page_competitor ON competitor_page(investigation_id, competitor_id, id)",
        """
        CREATE TRIGGER trg_competitor_page_requires_linked_evidence_insert
        BEFORE INSERT ON competitor_page
        WHEN NOT EXISTS (
            SELECT 1
              FROM investigation_competitor ic
              JOIN competitor_link_evidence cle
                ON cle.relation_id=ic.id AND cle.investigation_id=ic.investigation_id
              JOIN evidence e ON e.id=cle.evidence_id AND e.investigation_id=cle.investigation_id
             WHERE ic.investigation_id=NEW.investigation_id
               AND ic.competitor_id=NEW.competitor_id
               AND e.document_id=NEW.document_id
        )
        BEGIN
            SELECT RAISE(ABORT, 'competitor page requires evidence linked to the same company and source document');
        END
        """,
        """
        CREATE TRIGGER trg_competitor_page_requires_linked_evidence_update
        BEFORE UPDATE OF investigation_id, competitor_id, document_id ON competitor_page
        WHEN NOT EXISTS (
            SELECT 1
              FROM investigation_competitor ic
              JOIN competitor_link_evidence cle
                ON cle.relation_id=ic.id AND cle.investigation_id=ic.investigation_id
              JOIN evidence e ON e.id=cle.evidence_id AND e.investigation_id=cle.investigation_id
             WHERE ic.investigation_id=NEW.investigation_id
               AND ic.competitor_id=NEW.competitor_id
               AND e.document_id=NEW.document_id
        )
        BEGIN
            SELECT RAISE(ABORT, 'competitor page requires evidence linked to the same company and source document');
        END
        """,
    ],
    # v18: experimentos, observações e ligações à cadeia de evidências existente.
    [
        """
        CREATE TABLE opportunity_experiment (
            id                 INTEGER PRIMARY KEY,
            investigation_id   INTEGER NOT NULL,
            opportunity_id     INTEGER NOT NULL,
            title              TEXT NOT NULL CHECK (length(trim(title)) BETWEEN 1 AND 160),
            hypothesis         TEXT NOT NULL CHECK (length(trim(hypothesis)) BETWEEN 1 AND 3000),
            audience           TEXT NOT NULL CHECK (length(trim(audience)) BETWEEN 1 AND 2000),
            method             TEXT NOT NULL CHECK (length(trim(method)) BETWEEN 1 AND 2000),
            success_criteria   TEXT NOT NULL CHECK (length(trim(success_criteria)) BETWEEN 1 AND 2000),
            failure_criteria   TEXT NOT NULL CHECK (length(trim(failure_criteria)) BETWEEN 1 AND 2000),
            target_sample      INTEGER CHECK (target_sample IS NULL OR target_sample > 0),
            status             TEXT NOT NULL DEFAULT 'draft' CHECK (status IN (
                'draft', 'planned', 'running', 'completed', 'cancelled'
            )),
            result             TEXT CHECK (result IS NULL OR result IN (
                'supports', 'contradicts', 'mixed', 'inconclusive'
            )),
            result_summary     TEXT NOT NULL DEFAULT '',
            created_at         TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            updated_at         TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            UNIQUE (id, investigation_id),
            CHECK (
                (status='completed' AND result IS NOT NULL AND
                 result IN ('supports', 'contradicts', 'mixed', 'inconclusive') AND
                 length(trim(result_summary)) > 0)
                OR
                (status<>'completed' AND result IS NULL AND length(trim(result_summary))=0)
            ),
            FOREIGN KEY (opportunity_id, investigation_id)
                REFERENCES opportunity(id, investigation_id) ON DELETE CASCADE
        )
        """,
        "CREATE INDEX idx_opportunity_experiment_lookup ON opportunity_experiment(investigation_id, opportunity_id, status, id)",
        """
        CREATE TABLE opportunity_experiment_observation (
            id                 INTEGER PRIMARY KEY,
            investigation_id   INTEGER NOT NULL,
            experiment_id      INTEGER NOT NULL,
            observation_type   TEXT NOT NULL CHECK (observation_type IN (
                'public_complaint', 'interview', 'survey', 'demo_request',
                'pilot_participation', 'active_use', 'letter_of_intent',
                'payment', 'internal_test'
            )),
            observed_at        TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
                               CHECK (length(trim(observed_at)) > 0),
            summary            TEXT NOT NULL CHECK (length(trim(summary)) BETWEEN 1 AND 3000),
            quantity           INTEGER NOT NULL DEFAULT 1 CHECK (quantity > 0),
            interpretation     TEXT NOT NULL DEFAULT '',
            created_at         TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            UNIQUE (id, investigation_id),
            FOREIGN KEY (experiment_id, investigation_id)
                REFERENCES opportunity_experiment(id, investigation_id) ON DELETE CASCADE
        )
        """,
        "CREATE INDEX idx_opportunity_experiment_observation_lookup ON opportunity_experiment_observation(experiment_id, investigation_id, observed_at, id)",
        """
        CREATE TRIGGER trg_experiment_observation_requires_running
        BEFORE INSERT ON opportunity_experiment_observation
        WHEN NOT EXISTS (
            SELECT 1 FROM opportunity_experiment x
             WHERE x.id=NEW.experiment_id AND x.investigation_id=NEW.investigation_id
               AND x.status='running'
        )
        BEGIN
            SELECT RAISE(ABORT, 'observations require a running experiment');
        END
        """,
        """
        CREATE TABLE opportunity_experiment_observation_evidence (
            investigation_id INTEGER NOT NULL,
            observation_id   INTEGER NOT NULL,
            evidence_id      INTEGER NOT NULL,
            relation         TEXT NOT NULL CHECK (relation IN ('supports', 'contradicts', 'context')),
            rationale        TEXT NOT NULL DEFAULT '',
            created_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            PRIMARY KEY (observation_id, evidence_id),
            FOREIGN KEY (observation_id, investigation_id)
                REFERENCES opportunity_experiment_observation(id, investigation_id) ON DELETE CASCADE,
            FOREIGN KEY (evidence_id, investigation_id)
                REFERENCES evidence(id, investigation_id) ON DELETE CASCADE
        )
        """,
        "CREATE INDEX idx_experiment_observation_evidence_lookup ON opportunity_experiment_observation_evidence(evidence_id, investigation_id)",
        """
        CREATE TRIGGER trg_experiment_observation_evidence_requires_running
        BEFORE INSERT ON opportunity_experiment_observation_evidence
        WHEN NOT EXISTS (
            SELECT 1
              FROM opportunity_experiment_observation o
              JOIN opportunity_experiment x
                ON x.id=o.experiment_id AND x.investigation_id=o.investigation_id
             WHERE o.id=NEW.observation_id AND o.investigation_id=NEW.investigation_id
               AND x.status='running'
        )
        BEGIN
            SELECT RAISE(ABORT, 'observation evidence links require a running experiment');
        END
        """,
        """
        CREATE TABLE opportunity_experiment_event (
            id                 INTEGER PRIMARY KEY,
            investigation_id   INTEGER NOT NULL,
            experiment_id      INTEGER NOT NULL,
            event_type         TEXT NOT NULL CHECK (event_type IN (
                'created', 'updated', 'status_changed', 'observation_added',
                'observation_evidence_linked'
            )),
            previous_status    TEXT,
            new_status         TEXT,
            changed_fields_json TEXT NOT NULL DEFAULT '[]',
            snapshot_json      TEXT NOT NULL,
            reason             TEXT NOT NULL DEFAULT '',
            actor              TEXT NOT NULL DEFAULT 'local_user',
            created_at         TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            FOREIGN KEY (experiment_id, investigation_id)
                REFERENCES opportunity_experiment(id, investigation_id) ON DELETE CASCADE
        )
        """,
        "CREATE INDEX idx_opportunity_experiment_event_lookup ON opportunity_experiment_event(experiment_id, investigation_id, id)",
        """
        CREATE TRIGGER trg_experiment_status_transition
        BEFORE UPDATE OF status ON opportunity_experiment
        WHEN NEW.status <> OLD.status AND NOT (
            (OLD.status='draft' AND NEW.status IN ('planned', 'cancelled')) OR
            (OLD.status='planned' AND NEW.status IN ('running', 'cancelled')) OR
            (OLD.status='running' AND NEW.status IN ('completed', 'cancelled'))
        )
        BEGIN
            SELECT RAISE(ABORT, 'invalid opportunity experiment status transition');
        END
        """,
        """
        CREATE TRIGGER trg_experiment_core_fields_frozen
        BEFORE UPDATE OF title, hypothesis, audience, method, success_criteria,
                         failure_criteria, target_sample ON opportunity_experiment
        WHEN OLD.status IN ('running', 'completed', 'cancelled') AND (
            NEW.title IS NOT OLD.title OR NEW.hypothesis IS NOT OLD.hypothesis OR
            NEW.audience IS NOT OLD.audience OR NEW.method IS NOT OLD.method OR
            NEW.success_criteria IS NOT OLD.success_criteria OR
            NEW.failure_criteria IS NOT OLD.failure_criteria OR
            NEW.target_sample IS NOT OLD.target_sample
        )
        BEGIN
            SELECT RAISE(ABORT, 'experiment plan fields are frozen after execution starts');
        END
        """,
        """
        CREATE TRIGGER trg_experiment_terminal_immutable
        BEFORE UPDATE ON opportunity_experiment
        WHEN OLD.status IN ('completed', 'cancelled')
        BEGIN
            SELECT RAISE(ABORT, 'completed or cancelled experiment is immutable');
        END
        """,
    ],
    # v19: snapshots imutáveis da origem e validade da revisão por versão.
    [
        """
        CREATE TABLE search_document_version (
            id              INTEGER PRIMARY KEY,
            document_id     INTEGER NOT NULL REFERENCES search_document(id),
            version_hash    TEXT NOT NULL CHECK(length(version_hash)=64),
            content_hash    TEXT NOT NULL CHECK(length(content_hash)=64),
            kind            TEXT NOT NULL,
            url             TEXT NOT NULL,
            target_url      TEXT,
            title           TEXT NOT NULL DEFAULT '',
            text            TEXT NOT NULL DEFAULT '',
            author          TEXT NOT NULL DEFAULT '',
            published_at    TEXT,
            language        TEXT,
            country_context TEXT,
            source_id       INTEGER REFERENCES research_source(id),
            observed_at     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
            UNIQUE(document_id, version_hash),
            UNIQUE(id, document_id)
        )
        """,
        "CREATE INDEX idx_document_version_document ON search_document_version(document_id, id)",
        "ALTER TABLE search_document ADD COLUMN current_version_id INTEGER REFERENCES search_document_version(id)",
        "ALTER TABLE evidence ADD COLUMN origin_version_id INTEGER REFERENCES search_document_version(id)",
        "ALTER TABLE evidence ADD COLUMN reviewed_version_id INTEGER REFERENCES search_document_version(id)",
        "ALTER TABLE evidence_review_event ADD COLUMN source_version_id INTEGER REFERENCES search_document_version(id)",
        "ALTER TABLE evidence_review_event ADD COLUMN previous_reviewed_version_id INTEGER REFERENCES search_document_version(id)",
        "ALTER TABLE evidence_review_event ADD COLUMN reviewed_version_id INTEGER REFERENCES search_document_version(id)",
        """
        CREATE TRIGGER trg_document_current_version_cannot_clear
        BEFORE UPDATE OF current_version_id ON search_document
        WHEN OLD.current_version_id IS NOT NULL AND NEW.current_version_id IS NULL
        BEGIN
            SELECT RAISE(ABORT, 'current document version cannot be cleared');
        END
        """,
        """
        CREATE TRIGGER trg_document_version_immutable_update
        BEFORE UPDATE ON search_document_version
        BEGIN
            SELECT RAISE(ABORT, 'search_document_version rows are immutable');
        END
        """,
        """
        CREATE TRIGGER trg_document_version_immutable_delete
        BEFORE DELETE ON search_document_version
        BEGIN
            SELECT RAISE(ABORT, 'search_document_version rows are immutable');
        END
        """,
        """
        CREATE TRIGGER trg_document_current_version_owner
        BEFORE UPDATE OF current_version_id ON search_document
        WHEN NEW.current_version_id IS NOT NULL AND NOT EXISTS (
            SELECT 1 FROM search_document_version v
             WHERE v.id=NEW.current_version_id AND v.document_id=NEW.id
        )
        BEGIN
            SELECT RAISE(ABORT, 'current document version must belong to the document');
        END
        """,
        """
        CREATE TRIGGER trg_evidence_origin_version_required_insert
        BEFORE INSERT ON evidence
        WHEN NEW.origin_version_id IS NULL OR NOT EXISTS (
            SELECT 1 FROM search_document_version v
            JOIN search_document d ON d.id=v.document_id
             WHERE v.id=NEW.origin_version_id
               AND v.document_id=NEW.document_id
               AND d.current_version_id=v.id
        )
        BEGIN
            SELECT RAISE(ABORT, 'new evidence must reference the current source version');
        END
        """,
        """
        CREATE TRIGGER trg_evidence_origin_version_immutable
        BEFORE UPDATE OF origin_version_id ON evidence
        WHEN NEW.origin_version_id IS NOT OLD.origin_version_id
        BEGIN
            SELECT RAISE(ABORT, 'evidence origin version is immutable');
        END
        """,
        """
        CREATE TRIGGER trg_evidence_document_origin_consistency
        BEFORE UPDATE OF document_id ON evidence
        WHEN NOT EXISTS (
            SELECT 1 FROM search_document_version v
             WHERE v.id=NEW.origin_version_id AND v.document_id=NEW.document_id
        )
        BEGIN
            SELECT RAISE(ABORT, 'evidence origin version must belong to its source document');
        END
        """,
        """
        CREATE TRIGGER trg_evidence_reviewed_version_insert
        BEFORE INSERT ON evidence
        WHEN NEW.reviewed_version_id IS NOT NULL AND NOT EXISTS (
            SELECT 1 FROM search_document_version v
             WHERE v.id=NEW.reviewed_version_id AND v.document_id=NEW.document_id
        )
        BEGIN
            SELECT RAISE(ABORT, 'reviewed source version must belong to the evidence document');
        END
        """,
        """
        CREATE TRIGGER trg_evidence_reviewed_version_update
        BEFORE UPDATE OF reviewed_version_id, document_id ON evidence
        WHEN NEW.reviewed_version_id IS NOT NULL AND NOT EXISTS (
            SELECT 1 FROM search_document_version v
             WHERE v.id=NEW.reviewed_version_id AND v.document_id=NEW.document_id
        )
        BEGIN
            SELECT RAISE(ABORT, 'reviewed source version must belong to the evidence document');
        END
        """,
        """
        CREATE TRIGGER trg_evidence_acceptance_requires_current_version_insert
        BEFORE INSERT ON evidence
        WHEN NEW.review_status='accepted' AND NOT EXISTS (
            SELECT 1 FROM search_document d
             WHERE d.id=NEW.document_id
               AND d.current_version_id IS NOT NULL
               AND d.current_version_id=NEW.reviewed_version_id
        )
        BEGIN
            SELECT RAISE(ABORT, 'accepted evidence must be reviewed against the current source version');
        END
        """,
        """
        CREATE TRIGGER trg_evidence_acceptance_requires_current_version_update
        BEFORE UPDATE OF review_status, reviewed_version_id, document_id ON evidence
        WHEN NEW.review_status='accepted' AND NOT EXISTS (
            SELECT 1 FROM search_document d
             WHERE d.id=NEW.document_id
               AND d.current_version_id IS NOT NULL
               AND d.current_version_id=NEW.reviewed_version_id
        )
        BEGIN
            SELECT RAISE(ABORT, 'accepted evidence must be reviewed against the current source version');
        END
        """,
        """
        CREATE TRIGGER trg_evidence_review_event_versions_match_source
        BEFORE INSERT ON evidence_review_event
        WHEN EXISTS (
            SELECT 1 FROM evidence e
            JOIN search_document d ON d.id=e.document_id
            WHERE e.id=NEW.evidence_id AND e.investigation_id=NEW.investigation_id
              AND (
                  (NEW.source_version_id IS NOT NULL AND NOT EXISTS (
                      SELECT 1 FROM search_document_version v
                       WHERE v.id=NEW.source_version_id AND v.document_id=e.document_id
                  )) OR
                  (NEW.previous_reviewed_version_id IS NOT NULL AND NOT EXISTS (
                      SELECT 1 FROM search_document_version v
                       WHERE v.id=NEW.previous_reviewed_version_id AND v.document_id=e.document_id
                  )) OR
                  (NEW.reviewed_version_id IS NOT NULL AND NOT EXISTS (
                      SELECT 1 FROM search_document_version v
                       WHERE v.id=NEW.reviewed_version_id AND v.document_id=e.document_id
                  ))
              )
        )
        BEGIN
            SELECT RAISE(ABORT, 'review event versions must belong to the evidence source document');
        END
        """,
        """
        CREATE TRIGGER trg_document_version_change_reopens_evidence
        AFTER UPDATE OF current_version_id ON search_document
        WHEN OLD.current_version_id IS NOT NEW.current_version_id
             AND NEW.current_version_id IS NOT NULL
        BEGIN
            INSERT INTO evidence_review_event
                (evidence_id, investigation_id, previous_status, new_status, reason, reviewer,
                 source_version_id, previous_reviewed_version_id, reviewed_version_id)
            SELECT e.id, e.investigation_id, e.review_status, 'needs_review',
                   CASE WHEN OLD.current_version_id IS NULL
                        THEN 'Versão histórica da evidência legada não foi preservada; a origem não pode ser comprovada.'
                        ELSE 'A versão da fonte mudou; a evidência precisa ser conferida novamente.' END,
                   'system:source_version', NEW.current_version_id, e.reviewed_version_id, NULL
              FROM evidence e
             WHERE e.document_id=NEW.id AND e.review_status='accepted'
               AND e.reviewed_version_id IS NOT NEW.current_version_id;

            UPDATE evidence
               SET review_status='needs_review', reviewed_version_id=NULL,
                   updated_at=strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
             WHERE document_id=NEW.id AND review_status='accepted'
               AND reviewed_version_id IS NOT NEW.current_version_id;

            UPDATE competitor_page
               SET review_status='needs_review',
                   updated_at=strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
             WHERE document_id=NEW.id AND review_status='accepted';
        END
        """,
        """
        CREATE VIEW evidence_source_version_status AS
        SELECT e.id AS evidence_id,
               e.origin_version_id,
               ov.version_hash AS origin_version_hash,
               ov.content_hash AS origin_content_hash,
               e.reviewed_version_id,
               rv.version_hash AS reviewed_version_hash,
               rv.content_hash AS reviewed_content_hash,
               d.current_version_id,
               cv.version_hash AS current_version_hash,
               cv.content_hash AS current_content_hash,
               CASE
                   WHEN e.origin_version_id IS NULL OR d.current_version_id IS NULL THEN 'unknown'
                   WHEN e.origin_version_id=d.current_version_id THEN 'current'
                   ELSE 'superseded'
               END AS source_version_status,
               CASE
                   WHEN e.reviewed_version_id IS NULL THEN 'unreviewed'
                   WHEN e.reviewed_version_id=d.current_version_id THEN 'current'
                   ELSE 'outdated'
               END AS review_version_status
          FROM evidence e
          JOIN search_document d ON d.id=e.document_id
          LEFT JOIN search_document_version ov ON ov.id=e.origin_version_id
          LEFT JOIN search_document_version rv ON rv.id=e.reviewed_version_id
          LEFT JOIN search_document_version cv ON cv.id=d.current_version_id
        """,
    ],
    # v20: descoberta de documentos por busca/tarefa, derivada dos vínculos existentes.
    #
    # A view responde somente: "quais buscas e tarefas de orquestração encontraram
    # o documento associado a esta evidência, dentro da mesma investigação?".
    # Caminho: evidence.document_id -> search_hit.document_id -> search_hit.run_id
    # -> search_run (mesma investigação) -> orchestration_task (opcional).
    #
    # Contrato:
    #   * Há uma linha por (evidência, ocorrência de busca). Uma evidência pode ter
    #     várias linhas (o documento foi reencontrado) ou nenhuma (nenhum hit do
    #     documento nesta investigação). Não use DISTINCT: isso ocultaria descobertas.
    #   * Buscas sem tarefa (ex.: provider='manual_import') aparecem com
    #     orchestration_task_id e demais campos da tarefa NULL (LEFT JOIN). O mesmo
    #     vale se a tarefa for excluída (search_run.orchestration_task_id é SET NULL).
    #   * O filtro por investigation_id é obrigatório: search_document é global e o
    #     mesmo documento pode ter sido encontrado em outras investigações.
    #   * É descoberta do DOCUMENTO, não suporte a hipótese: não afirma que a tarefa
    #     produziu o trecho, que confirma a hipótese da tarefa, que o documento é
    #     fonte independente, nem qual versão da fonte a tarefa viu (search_hit não
    #     guarda versão; use evidence.origin_version_id para a versão da evidência).
    #   * payload_json é exposto como armazenado; interprete-o no chamador.
    [
        """
        CREATE VIEW evidence_document_discovery AS
        SELECT e.id                    AS evidence_id,
               e.investigation_id      AS investigation_id,
               e.document_id           AS document_id,
               h.id                    AS hit_id,
               r.id                    AS search_run_id,
               r.provider              AS provider,
               r.query                 AS query,
               r.ran_at                AS ran_at,
               r.orchestration_task_id AS orchestration_task_id,
               t.run_id                AS orch_run_id,
               t.task_key              AS task_key,
               t.facet_id              AS facet_id,
               t.payload_json          AS payload_json
          FROM evidence e
          JOIN search_hit h ON h.document_id=e.document_id
          JOIN search_run r ON r.id=h.run_id AND r.investigation_id=e.investigation_id
          LEFT JOIN orchestration_task t ON t.id=r.orchestration_task_id
        """,
    ],
]


def _backfill_document_metadata(conn) -> None:
    """Completa fonte, hash e data de coleta de documentos legados, idempotentemente."""
    rows = conn.execute(
        "SELECT id, provider, url, title, text, source_id, content_hash, collected_at "
        "FROM search_document WHERE source_id IS NULL OR content_hash IS NULL OR collected_at IS NULL"
    ).fetchall()
    if not rows:
        return
    with transaction(conn):
        for row in rows:
            source_id = row["source_id"] or ensure_source(conn, row["url"], row["provider"])
            payload = f"{row['title'] or ''}\0{row['text'] or ''}".encode("utf-8")
            digest = hashlib.sha256(payload).hexdigest()
            conn.execute(
                "UPDATE search_document SET source_id=?, content_hash=COALESCE(content_hash, ?), "
                "collected_at=COALESCE(collected_at, last_seen_at, first_seen_at) WHERE id=?",
                (source_id, digest, row["id"]),
            )


def _backfill_document_versions(conn) -> None:
    """Cria a versão-base dos documentos existentes sem inventar origem legada.

    Evidências anteriores à v19 permanecem com origin_version_id NULL. Se
    estavam aceitas, o trigger de mudança de versão as reabre para revisão.
    """
    from intel.source_versions import ensure_current_version

    rows = conn.execute(
        "SELECT id FROM search_document WHERE current_version_id IS NULL ORDER BY id"
    ).fetchall()
    if not rows:
        return
    with transaction(conn):
        for row in rows:
            ensure_current_version(conn, row["id"])


def migrate(conn) -> int:
    """Aplica migrações e completa metadados/versionamento de forma idempotente."""
    atual = schema_version(conn)
    if atual > len(MIGRATIONS):
        raise RuntimeError(
            f"O banco está na versão {atual}, mas este programa conhece até "
            f"a versão {len(MIGRATIONS)}. Atualize o programa."
        )
    for versao in range(atual + 1, len(MIGRATIONS) + 1):
        with transaction(conn):
            for comando in MIGRATIONS[versao - 1]:
                conn.execute(comando)
            conn.execute(f"PRAGMA user_version = {versao}")
    if schema_version(conn) >= 6:
        _backfill_document_metadata(conn)
    if schema_version(conn) >= 19:
        _backfill_document_versions(conn)
    return schema_version(conn)
