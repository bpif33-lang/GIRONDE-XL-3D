!                     *********************
                      SUBROUTINE CALCS3D_O2
!                     *********************
!
     & (NPOIN3,NPOIN2,NPLAN,WATTEMP,O2SATU,DEMBEN,FORMK2,K1,K44,K22,
     &  PHOTO,RESP,TN,TEXP,TIMP,T31,T32,T21,HPROP,ZPROP,UN,VN)
!
!***********************************************************************
! WAQTEL   V8P1
!***********************************************************************
!
! Modifications EPO diverses sur module O2:
!   - Affectation d'une valeur par défaut pour CS si FORMCS=0
!   - Demande benthique appliquée au plan 1 et non à la surface
!   - ccO2 minimale pour application des termes puits dans le 2d membre
!   - Mise à zéro des termes sources/puits hors estuaire (conservation)
!
!***********************************************************************
!
!brief    COMPUTES SOURCE TERMS FOR O2 WAQ PROCESS FOR 3D CASE
!
!history  R. ATA
!+        21/02/2016
!+        V7P2
!+       CREATION
!
!history  S.E. BOURBAN (HRW)
!+        07/06/2017
!+        V7P3
!+        Indexing tracer (IND_*) to avoid conflicting naming convention
!+        between user defined tracers, water quality processes and
!+        ice processes. Introduction of the array RANK_*.
!
!history  S.E. BOURBAN (HRW)
!+        25/09/2017
!+        V7P3
!+        TEXP and TIMP are now additive to account for a variety of
!+        of sources / sinks on a given TRACER
!
!~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
!| DEMBEN        |-->| BENTIC DEMAND
!| DT            |-->| TIME STEP
!| FORMK2        |-->| FORMULA FOR COMPUTINK K2
!| HPROP         |-->| PROPAGATION DEPTH
!| K1            |-->| CONST. OF DEGRADATION KINETIC OF ORGANIC LOAD
!| K22           |<--| CONST. OF REAERATION
!| K44           |-->| CONST. OF NITRIFICATION KINETIC
!| MASSOU        |<--| MASS OF TRACER ADDED BY SOURCE TERM
!| NPOIN         |-->| NUMBER OF NODES IN THE MESH
!| O2SATU        |<--| O2 SATURATION DENSITY OF WATER (CS)
!| PHOTO         |-->| PHOTOSYNTHESIS
!| WATTEMP       |-->| TEMPERATURE OF WATER (DEG CELSIUS)
!| T1,T2         |-->| WORKING ARRAYS
!| TEXP          |<--| EXPLICIT SOURCE TERM.
!| TIMP          |<--| IMPLICIT SOURCE TERM.
!| TN            |-->| TRACERS AT TIME N
!| UN,VN         |-->| VELOCITY COMPONENTS AT TIME N
!| ZPROP         |-->| PROPAGATION ELEVATION
!~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
!

      USE BIEF
      USE DECLARATIONS_SPECIAL
      USE DECLARATIONS_WAQTEL,ONLY: FORMCS,K2,SECTODAY,
     &  IND_T,IND_O2,IND_OL,IND_NH4
      USE INTERFACE_PARALLEL
      USE INTERFACE_WAQTEL, EX_CALCS3D_O2 => CALCS3D_O2
	  !*** Modif EPO ***************************************************
	  USE DECLARATIONS_TELEMAC3D, ONLY : X,Y
	  !*** Fin Modif EPO ***********************************************
!
      IMPLICIT NONE
!
!+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+
!
!
      INTEGER          , INTENT(IN   ) :: NPOIN2,NPOIN3,NPLAN
      INTEGER          , INTENT(IN   ) :: FORMK2
      DOUBLE PRECISION , INTENT(IN   ) :: DEMBEN,WATTEMP
	  DOUBLE PRECISION , INTENT(IN   ) :: PHOTO,RESP,K1,K44
	  !*** Modif EPO ***************************************************
	  DOUBLE PRECISION 				   :: PHOTO1,RESP1
	  !*** Fin Modif EPO ***********************************************
      DOUBLE PRECISION , INTENT(INOUT) :: O2SATU,K22
      TYPE(BIEF_OBJ)   , INTENT(IN   ) :: TN,HPROP,UN,VN,ZPROP
      TYPE(BIEF_OBJ)   , INTENT(INOUT) :: TEXP,TIMP,T31,T32,T21
!
!+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+
!
!     LOCAL VARIABLES
      INTEGER                     :: I,J
      DOUBLE PRECISION, PARAMETER :: EPS=1.D-3
      DOUBLE PRECISION, PARAMETER :: CORR1=1.065D0
      DOUBLE PRECISION, PARAMETER :: CORR2=1.0241D0
      DOUBLE PRECISION            :: BENCORR,PMOINR,CONV_K1,CONV_K44
      DOUBLE PRECISION            :: POWER
      INTRINSIC MAX
!
!*** Modif EPO *********************************************************
!
      DOUBLE PRECISION, PARAMETER :: CCO2MIN=1.D-6
!
      !PMOINR  = (PHOTO-RESP)*SECTODAY
	  PHOTO1=PHOTO*SECTODAY
	  RESP1=RESP*SECTODAY
!
!*** Fin Modif EPO *****************************************************
!	  
!     CONVERT DAYS TO SECONDS
      CONV_K44= K44   *SECTODAY
      CONV_K1 = K1    *SECTODAY
      BENCORR = DEMBEN*SECTODAY
      POWER   = WATTEMP-20.D0	  
      DO I=1,NPOIN3
        IF( IND_T.GT.0 ) POWER=TN%ADR(IND_T)%P%R(I)-20.D0
		!write(LU,*) 'T = ',TN%ADR(IND_T)%P%R(I)
!       CORR2T AND BENCOR STOCKED HERE IN T31,T32
        T31%R(I)=CORR2**POWER
        T32%R(I)=BENCORR*(CORR1**POWER)
      ENDDO
!
!     COMPUTE CS (O2SATU, STOCKED IN T21)
!
      IF( IND_T.EQ.0 )THEN
        CALL SATUR_O2(O2SATU,FORMCS,WATTEMP,EPS)
        CALL OS('X=C     ',X=T21,C=O2SATU       )
      ELSE
!*** Modif EPO *********************************************************
! Pour éviter d'avoir une valeur énorme par défaut pour CS lorsque 
! FORMCS = 0 (pas défini dans SATUR_O2 visiblement)	  
        DO I=1,NPOIN2
		  IF (FORMCS.EQ.0) THEN
		    CALL OS('X=C     ',X=T21,C=O2SATU       )
		  ELSE
            J=(NPLAN-1)*NPOIN2+I
            CALL SATUR_O2(T21%R(I),FORMCS,TN%ADR(IND_T)%P%R(J),EPS)
		  ENDIF
        ENDDO
!*** Fin Modif EPO *****************************************************		
      ENDIF
	  
!
!     COMPUTE K2
!
      CALL REAER(FORMK2,K2,K22,NPOIN2,NPLAN,UN,VN,HPROP,EPS)
!     CONVERT DAY TO SEC
      CALL OS('X=CX    ',X=K2,C=SECTODAY)
!
!     COMPUTE RS (DONE IN DIFSOU)
!
!----------------------------------------------------------------------
!     LET'S NOW COMPUTE SOURCE TERMS
!
!     FIRST TRACER O2 (RANK IND_O2)
!     warning: here there are lots of choices that can be changed
!              by the user:
!              1- reareration is considered for only water surface,
!              2- bentic demand concerns only the bottom or all the water
!              column (here the second choice is considered)
!              these choices and many others, have to be decided by WAQ
!              experts
!
!     EXPLICIT PART
!     =============
!
!*** Modif EPO *********************************************************
!
! Demande benthique appliquée au plan 1 et non à la surface.
!
!     SURFACE SOURCES
      DO I=1,NPOIN2
!	  
	    ! Terme explicite en surface (>0, réaération)
        J=(NPLAN-1)*NPOIN2+I
        TEXP%ADR(IND_O2)%P%R(J) = TEXP%ADR(IND_O2)%P%R(J) +
     &    T31%R(J)*K2%R(I)*MAX((T21%R(I)-TN%ADR(IND_O2)%P%R(J)),0.D0)
!                 O2 CONCENTRATION CAN NOT BE GREATER THAN SATURATED
!     &    T32%R(I)/MAX(EPS,ZPROP%R(J))
!
        ! Terme explicite au fond (<0, dmd benth. si ccO2 >= CCO2MIN)
		IF (TN%ADR(IND_O2)%P%R(I).GE.CCO2MIN) THEN
          TEXP%ADR(IND_O2)%P%R(I) = TEXP%ADR(IND_O2)%P%R(I) -
     &                              T32%R(I)/MAX(EPS,ZPROP%R(J))
        ENDIF
!	 
      ENDDO	 
      !write(LU,*) T21%R(216),TN%ADR(IND_O2)%P%R(466224)
!
!     ADD PHOTOSYNTHESIS - RESPIRATION
!
      CALL OS('X=X+C   ',X=TEXP%ADR(IND_O2)%P,C=PHOTO1)
!
!     THE REMAINING TERMS
!
! Ici, on n'active les termes puits des équations que si [O2]>=CCO2MIN
! pour éviter d'avoir des concentrations négatives :-).
!
      DO I=1,NPOIN3
	    ! O2
	    IF (TN%ADR(IND_O2)%P%R(I).GE.CCO2MIN) THEN
		  TEXP%ADR(IND_O2)%P%R(I)=TEXP%ADR(IND_O2)%P%R(I)
     &            -CONV_K1*TN%ADR(IND_OL)%P%R(I)
     &            -CONV_K44*TN%ADR(IND_NH4)%P%R(I)
     &            -RESP1	 
	      ! OL
	      TIMP%ADR(IND_OL)%P%R(I)=TIMP%ADR(IND_OL)%P%R(I)+CONV_K1
		  ! NH4
		  TIMP%ADR(IND_NH4)%P%R(I)=TIMP%ADR(IND_NH4)%P%R(I)+CONV_K44
		ENDIF
	  ENDDO
	  !
	  ! Mise à zéro des échanges sur partie extérieure à la Gironde
	  ! pour éviter des valeurs aberrantes sur la zone océanique
	  DO I=1,NPOIN2
		IF ((Y(I).GT.6520000.D0).OR.(X(I).LT.376000.D0)) THEN
	        DO J=1,NPLAN
	          TEXP%ADR(IND_O2)%P%R(I+(J-1)*NPOIN2)=0.D0
		      TIMP%ADR(IND_OL)%P%R(I+(J-1)*NPOIN2)=0.D0
		      TIMP%ADR(IND_NH4)%P%R(I+(J-1)*NPOIN2)=0.D0
			ENDDO
		ENDIF
	  ENDDO
	  !CALL OS('X=0     ',X=TEXP%ADR(IND_O2)%P)
	  !write(LU,*) TEXP%ADR(IND_O2)%P%R(466292),
      !&            TEXP%ADR(IND_O2)%P%R(477660)
	  !write(LU,*) TIMP%ADR(IND_OL)%P%R(466292),
      !&            TIMP%ADR(IND_OL)%P%R(477660)
	  !write(LU,*) TIMP%ADR(IND_NH4)%P%R(466292),
      !&            TIMP%ADR(IND_NH4)%P%R(477660)
	  !write(LU,*)  ' '
	 
!      CALL OS('X=X+CY  ',X=TEXP%ADR(IND_O2)%P,Y=TN%ADR(IND_OL)%P,
!     &         C=-CONV_K1 )
!      CALL OS('X=X+CY  ',X=TEXP%ADR(IND_O2)%P,Y=TN%ADR(IND_NH4)%P,
!     &         C=-CONV_K44)
!     IMPLICIT PART:
!     ==============
!     SOFAR, ALL TERMS ARE EXPLICIT FOR O2. CHANGE
!     IF THERE ARE DISAPPOINTING RESULTS
!
!     SECOND TRACER [L] ORGANIC LOAD
!
!      CALL OS('X=C     ',X=TIMP%ADR(IND_OL)%P,C=CONV_K1)
!      CALL OS('X=X+C   ',X=TIMP%ADR(IND_OL)%P,C=CONV_K1)
!
!     THIRD TRACER [NH4]
!
!      CALL OS('X=C     ',X=TIMP%ADR(IND_NH4)%P,C=CONV_K44)
!      CALL OS('X=X+C   ',X=TIMP%ADR(IND_NH4)%P,C=CONV_K44)
!
!     MASS BALANCE: MASS ADDED BY EXPLICIT TERMS (TO CHECK)
!
!*** Fin Modif EPO *****************************************************
!
      RETURN
      END
