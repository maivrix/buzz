-- Enforce the relay-operator roster audit trail's append-only contract in the
-- database. Migration 0039 created the table and application writers only
-- INSERT, but the owning Buzz role could still issue ordinary UPDATE, DELETE,
-- or TRUNCATE statements. Reuse the generic rejection functions introduced by
-- migration 0041 so brownfield databases gain the same fail-closed protection
-- as fresh desired-state bootstraps without changing 0039's frozen checksum.

CREATE TRIGGER relay_operator_audit_immutable
    BEFORE UPDATE OR DELETE ON relay_operator_audit
    FOR EACH ROW EXECUTE FUNCTION nip_fi_reject_row_mutation_v1();

CREATE TRIGGER relay_operator_audit_no_truncate
    BEFORE TRUNCATE ON relay_operator_audit
    FOR EACH STATEMENT EXECUTE FUNCTION nip_fi_reject_truncate_v1();
