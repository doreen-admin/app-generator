// The generated test helper of ac_run creates a plan, a version and a parameter set, but no link
// between the parameter set and the version: a many-to-many relation, which dependencyValues()
// cannot add. The fixture's hand-written afterDependencies() (custom_helper/ac_run.ts) adds it
// (Issue #1495). Without the link the generated ac_run specs fail: the parameter-set picker offers
// nothing and the save rule refuses the record.
type Deps = { acPlan: { id: string }; acVersion: { id: string; ac_plan_id: string }; acParam: { id: string } };
type Run = { id: string; ac_version_id: string; ac_param_id: string | null };

describe('generated test helper: hand-written afterDependencies()', () => {
  beforeEach(() => {
    cy.task('db:reset');
    cy.task('db:seed');
  });

  it('links the parameter set to the version populate<Entity>Dependencies() returns', () => {
    cy.task<Deps>('db:populateAcRunDependencies').then((deps) => {
      expect(deps.acVersion.ac_plan_id).to.eq(deps.acPlan.id);
      cy.task<string[]>('db:getAcParamVersionIds', deps.acParam.id).should('deep.equal', [deps.acVersion.id]);
    });
  });

  it('gives every populated record a parameter set linked to its version, once', () => {
    cy.task<Run[]>('db:populateAcRunFull', 2).then((runs) => {
      expect(runs).to.have.length(2);
      runs.forEach((run) => {
        expect(run.ac_param_id).to.be.a('string');
        cy.task<string[]>('db:getAcParamVersionIds', run.ac_param_id).should('deep.equal', [run.ac_version_id]);
      });
    });
  });
});
