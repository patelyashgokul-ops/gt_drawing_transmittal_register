import { Component, onMounted, signal, useProps } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { standardActionServiceProps } from "@web/webclient/actions/action_plugin";
import { _t } from "@web/core/l10n/translation";

const MODEL = "gt.drawing.dashboard";

class DrawingCenter extends Component {
    static template = "gt_drawing.Center";
    props = useProps({ ...standardActionServiceProps });

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        const { project, company } = this.props.action.params || {};
        this.filters = signal({ project, company });
        this.data = signal(null);
        this.error = signal("");
        this.busy = signal(false);
        this.expanded = signal(false);
        this.fields = {
            company: _t("Company"), project: _t("Project"), discipline: _t("Discipline"),
            drawing: _t("Drawing"), recipient: _t("Recipient"), owner: _t("Drawing owner"),
        };
        this.labels = {
            registered: _t("Active drawings"), published: _t("Published drawings"),
            archived: _t("Archived drawings"), issued: _t("Issued transmittals"),
            positions: _t("Required positions"), covered: _t("Current revision coverage"),
            acknowledged: _t("Current acknowledged positions"), outdated: _t("Outdated copies"),
            missing: _t("Missing distribution"), gaps: _t("Redistribution required"),
            pending: _t("Pending acknowledgements"), overdue: _t("Overdue acknowledgements"),
            failed: _t("Failed deliveries"), drafts: _t("Redistribution drafts"),
            unassigned: _t("Unassigned follow-ups"),
        };
        this.help = {
            outdated: _t("Older formal issues remain uncovered. Review recipients for redistribution."),
            missing: _t("No previous formal issue. Prepare initial distribution."),
            failed: _t("Unresolved current positions with failure evidence. Review attempts before retrying."),
            overdue: _t("Pending assignments past the original deadline. Review follow-ups."),
            stale: _t("Draft targets have changed. Review revisions before issue."),
            unassigned: _t("No eligible owner. Review distribution and drawing responsibilities."),
        };
        this.meanings = {
            registered: _t("Active register entries in scope, including unpublished drawings."),
            published: _t("Active drawings with a current published revision."),
            archived: _t("Inactive drawing register entries, excluded from current coverage."),
            issued: _t("Distinct live formal issues, regardless of the activity period."),
            positions: _t("One position per published drawing and required individual."),
            covered: _t("Required positions with a valid formal issue of the current revision."),
            acknowledged: _t("Positions with recorded receipt of the exact current revision."),
            gaps: _t("Initial and replacement issues still required, including cancelled coverage."),
            pending: _t("Exact live assignments requiring receipt, including earlier revisions."),
            drafts: _t("Prepared redistribution transmittals awaiting formal issue."),
        };
        this.segments = {
            acknowledged: _t("Current and acknowledged"), waiting: _t("Current · receipt pending"),
            optional: _t("Current · receipt optional"), outdated: _t("Outdated distribution"),
            missing: _t("Never distributed"), other: _t("Cancellation or other gap"),
        };
        this.receipts = {
            required: _t("Required assignments"), done: _t("Acknowledged"),
            timely: _t("Pending within deadline"), overdue: _t("Overdue"),
            age1: _t("1–7 days"), age8: _t("8–14 days"), age15: _t("15–30 days"), age31: _t("Over 30 days"),
        };
        onMounted(() => this.refresh());
    }

    async refresh() {
        const request = (this.request || 0) + 1;
        this.request = request;
        const filters = this.filters();
        if (filters.period === "custom" && (!filters.start || !filters.end)) {
            this.busy.set(false);
            this.error.set(_t("Enter both activity dates."));
            return;
        }
        this.busy.set(true);
        this.error.set("");
        try {
            const data = await this.orm.call(MODEL, "dashboard", [filters]);
            if (request === this.request) {
                this.data.set(data);
            }
        } catch {
            if (request === this.request) {
                this.error.set(_t("Unable to load this scope. Check access and date order, or clear filters."));
            }
        } finally {
            if (request === this.request) {
                this.busy.set(false);
            }
        }
    }

    change(key, value) {
        const next = { ...this.filters() };
        if (key === "company" || key === "project") {
            for (const child of ["discipline", "drawing", "recipient", "owner"]) {
                delete next[child];
            }
            if (key === "company") {
                delete next.project;
            }
        }
        if (key === "period") {
            delete next.start;
            delete next.end;
        }
        if (value) {
            next[key] = this.fields[key] ? Number(value) : value;
        } else {
            delete next[key];
        }
        this.filters.set(next);
        this.refresh();
    }

    clear() {
        this.filters.set({});
        this.refresh();
    }

    create(model) {
        const { company, project } = this.filters();
        const context = {};
        if (company) {
            context.default_company_id = company;
        }
        if (project) {
            context.default_project_id = project;
        }
        this.action.doAction({
            type: "ir.actions.act_window", res_model: "gt.drawing." + model,
            views: [[false, "form"]], context,
        });
    }

    async open(key) {
        const action = await this.orm.call(MODEL, "dashboard", [this.filters(), key]);
        return this.action.doAction(action);
    }
}
registry.category("actions").add("gt_drawing.center", DrawingCenter);
