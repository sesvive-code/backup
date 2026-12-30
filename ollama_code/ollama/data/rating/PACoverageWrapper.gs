package ext.lob.pa.rating


uses gw.rating.flow.CoverageWrapper

uses java.math.BigDecimal

class PACoverageWrapper implements CoverageWrapper {

  var _coverage : Coverage

  construct(coverage : Coverage) {
    _coverage = coverage
  }

  override property get PatternCode() : String {
    return _coverage.PatternCode
  }

  property get Name() : String {
    return _coverage.DisplayName
  }

  property get Limit() : String {
    switch (typeof _coverage) {
      case PALiabilityCov:
        return _coverage.PALiabilityTerm.DisplayValue
      case PAExcessElectronicsCov:
        return _coverage.PAExcessElectronicsLimitTerm.DisplayValue
      case PARentalCov:
        return _coverage.PARentalTerm.DisplayValue
      case PATowingLaborCov:
        return _coverage.TowingAndLaborLimitTerm.DisplayValue
      case PAMedPayCov:
        return _coverage.PAMedLimitTerm.DisplayValue
    }
    return null
  }

  property get Deductible() : String {
    switch (typeof _coverage) {
      case PACollisionCov:
        return _coverage.PACollDeductibleTerm.DisplayValue
    }
    return null
  }
}